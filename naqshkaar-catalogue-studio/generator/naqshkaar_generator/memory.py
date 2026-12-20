"""How much main memory and graphics memory each stage took, and a clear stop before either runs out.

On a 16 GB computer Docker's Linux has less than that for itself. When it is full, the kernel ends the worker without a
word; a message that says what was missing is worth more.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

GB = 1024 ** 3
KEEP_FREE_GB = 1.5  # main memory that has to stay free when a stage starts
LOW_GB = 0.5  # reached in the middle of a stage: the next step does not start


class NotEnoughMemory(RuntimeError):
    """Stopped before main or graphics memory ran out. A person has to make room first: not tried again by itself."""


def _number(path: str) -> int | None:
    try:
        text = Path(path).read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def free_ram_gb() -> float | None:
    """Main memory still free for this process, also inside a container with a limit. None: not known here."""
    free = []
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                free.append(int(line.split()[1]) * 1024)
    except OSError:
        pass
    limit, used = _number("/sys/fs/cgroup/memory.max"), _number("/sys/fs/cgroup/memory.current")
    if limit is not None and used is not None:
        free.append(limit - used)
    return min(free) / GB if free else None


def used_ram_gb() -> float | None:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024 / GB
    except OSError:
        pass
    return None


def free_vram_gb() -> float | None:
    try:
        import torch

        return torch.cuda.mem_get_info()[0] / GB if torch.cuda.is_available() else None
    except (ImportError, AttributeError):
        return None


class Stages:
    """``with stages("texture", vram_gb=5):`` refuses to start without the room, then notes what was used."""

    def __init__(self, sample_seconds: float = 0.25) -> None:
        self.done: list[dict[str, Any]] = []
        self.sample_seconds = sample_seconds
        self.low: str | None = None

    def check(self, name: str, vram_gb: float = 0.0) -> None:
        if self.low:
            raise NotEnoughMemory(self.low)
        ram = free_ram_gb()
        if ram is not None and ram < KEEP_FREE_GB:
            raise NotEnoughMemory(
                f"Stopped before '{name}': only {ram:.1f} GB of main memory is free and {KEEP_FREE_GB} GB is needed. "
                "Close other programs, or give Docker more memory in .wslconfig, then run the job again.")
        vram = free_vram_gb()
        if vram is not None and vram < vram_gb:
            raise NotEnoughMemory(
                f"Stopped before '{name}': only {vram:.1f} GB of graphics memory is free and about {vram_gb:.1f} GB is "
                "needed. Close programs that use the graphics card, or choose a smaller pipeline_type.")

    @contextmanager
    def __call__(self, name: str, vram_gb: float = 0.0):
        self.check(name, vram_gb)
        peak, least = [used_ram_gb()], [free_ram_gb()]
        stop = threading.Event()

        def watch() -> None:
            while not stop.wait(self.sample_seconds):
                peak.append(used_ram_gb())
                least.append(free_ram_gb())

        cuda = _cuda()
        if cuda:
            cuda.reset_peak_memory_stats()
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        started = time.time()
        try:
            yield
        finally:
            stop.set()
            watcher.join()
            peak.append(used_ram_gb())
            least.append(free_ram_gb())
            known = [p for p in peak if p is not None]
            free = [f for f in least if f is not None]
            if free and min(free) < LOW_GB:
                self.low = (f"Main memory nearly ran out during '{name}' ({min(free):.1f} GB left). Stopped before the next "
                            "stage. Close other programs, or give Docker more memory in .wslconfig, then run the job again.")
            self.done.append({
                "stage": name, "seconds": round(time.time() - started, 1),
                "peak_ram_gb": round(max(known), 2) if known else None,
                "least_free_ram_gb": round(min(free), 2) if free else None,
                "peak_vram_gb": round(cuda.max_memory_reserved() / GB, 2) if cuda else None,
            })


def _cuda():
    try:
        import torch

        return torch.cuda if torch.cuda.is_available() else None
    except ImportError:
        return None
