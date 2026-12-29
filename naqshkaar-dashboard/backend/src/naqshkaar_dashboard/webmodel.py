"""Calls webmodel/web.mjs (glTF-Transform on Node): makes the light file the app loads, or unpacks a compressed one.

Node does this part because the tools that simplify without tearing textures, and write Draco and WebP, live there.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from naqshkaar_dashboard import mesh
from naqshkaar_dashboard.config import get_settings


class WebModelError(Exception):
    """The light file could not be made. The message says what to do about it."""


def missing() -> str | None:
    """What has to be installed on this computer before any model can be checked."""
    if shutil.which("node") is None:
        return "Node.js is not installed on the dashboard's computer (version 20 or later). Models wait until it is."
    if not (get_settings().webmodel_dir / "node_modules").is_dir():
        return "The model tool is not installed: run `npm ci` in naqshkaar-dashboard/webmodel. Models wait until then."
    return None


def version() -> str:
    """The version of the tool in webmodel/. A light file of any other version is made again before it is used."""
    return _version(str(get_settings().webmodel_dir / "package.json"))


@lru_cache
def _version(package: str) -> str:
    return json.loads(Path(package).read_text(encoding="utf-8"))["version"]


def made_with(data: bytes) -> str | None:
    """Which version of the tool made this light file, as the file says itself."""
    extras = (mesh.read_glb(data)[0].get("asset") or {}).get("extras")
    return extras.get("naqshkaar_light") if isinstance(extras, dict) else None


def build(data: bytes) -> tuple[bytes, dict[str, Any]]:
    """The fitted model made light. Also what was measured on the written file: triangles, bytes, min, max, textures, and
    the share of the colour's fine detail that was kept."""
    s = get_settings()
    return _run("web", data, "--triangles", s.web_triangles, "--texture", s.web_texture_px, "--surface", s.web_surface_px,
                "--quality", s.web_quality)  # fmt: skip


def decode(data: bytes) -> bytes:
    """The same model without Draco, quantization or WebP, so it can be measured here."""
    return _run("decode", data)[0]


def dress(light: bytes, bedding: bytes) -> tuple[bytes, dict[str, Any]]:
    """The app's file with the bedding in it, as nodes of its own. The model's own shape and pictures are not made anew."""
    with tempfile.TemporaryDirectory(prefix="bedding-") as folder:
        extra = Path(folder) / "bedding.glb"
        extra.write_bytes(bedding)
        return _run("dress", light, "--with", extra)


def _run(mode: str, data: bytes, *options: object) -> tuple[bytes, dict[str, Any]]:
    tool: Path = get_settings().webmodel_dir / "web.mjs"
    node = shutil.which("node")
    problem = missing()
    if problem or node is None:
        raise WebModelError(problem or "Node.js is not installed")
    with tempfile.TemporaryDirectory(prefix="webmodel-") as folder:
        source, target = Path(folder) / "in.glb", Path(folder) / "out.glb"
        source.write_bytes(data)
        try:
            done = subprocess.run(  # noqa: S603 - our own script, no shell
                [node, str(tool), mode, str(source), str(target), *map(str, options)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
            )  # fmt: skip
        except subprocess.TimeoutExpired as exc:
            # the computer was too busy, or the file is extreme: not a verdict on the model
            raise TimeoutError("making the light file took more than 5 minutes") from exc
        if done.returncode != 0:
            raise WebModelError((done.stderr.strip().splitlines() or ["the model tool failed"])[0][:500])
        return target.read_bytes(), json.loads(done.stdout.strip().splitlines()[-1])
