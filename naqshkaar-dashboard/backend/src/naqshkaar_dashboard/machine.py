"""How much memory and disk this computer has left. A laptop with 8 GB cannot do two heavy things at once."""

from __future__ import annotations

import ctypes
import shutil
import sys
import threading
from pathlib import Path

GB = 1024**3

# One heavy thing at a time in this process: checking a model, cutting a picture out, making a light file.
HEAVY = threading.Lock()


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
        (name, ctypes.c_ulonglong)
        for name in ("total", "free", "total_page", "free_page", "total_virtual", "free_virtual", "free_extended")
    ]


def memory_gb() -> tuple[float, float] | None:
    """(free, total) in GB; None where it cannot be asked."""
    if sys.platform == "win32":
        status = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return status.free / GB, status.total / GB
    try:
        lines = Path("/proc/meminfo").read_text(encoding="ascii").splitlines()
    except OSError:
        return None
    found = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in lines if ":" in line}
    return found["MemAvailable"] / GB, found["MemTotal"] / GB


def disk_gb(folder: Path) -> tuple[float, float]:
    """(free, total) in GB of the drive this folder is on."""
    while not folder.exists():
        folder = folder.parent
    usage = shutil.disk_usage(folder)
    return usage.free / GB, usage.total / GB


def short_of(need_memory_gb: float, folder: Path, need_disk_gb: float = 1.0) -> str | None:
    """Why something heavy cannot start now, in words; None: it can."""
    memory = memory_gb()
    if memory is not None and memory[0] < need_memory_gb:
        return (f"Waiting for free memory: {memory[0]:.1f} GB is free, about {need_memory_gb:.1f} GB is needed. "
                "Close other programs (a browser takes the most) and it goes on by itself.")  # fmt: skip
    disk = disk_gb(folder)
    if disk[0] < need_disk_gb:
        return f"Waiting for free disk space: {disk[0]:.1f} GB is left, {need_disk_gb:.1f} GB is needed."
    return None
