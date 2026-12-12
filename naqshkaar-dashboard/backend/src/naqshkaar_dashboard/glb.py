"""Minimal GLB container check for uploads: catches a wrong file or a cut-short upload before it is
stored. Phase 4 adds the real qualification (mesh, scale, glTF validator)."""

from __future__ import annotations

import json
import struct


def check_glb(data: bytes) -> None:
    """Raise ValueError with a readable reason unless `data` looks like a complete GLB 2.0 file."""
    if len(data) < 20:
        raise ValueError(f"{len(data)} bytes is too short to be a GLB file")
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF":
        raise ValueError("not a GLB file (it does not start with 'glTF')")
    if version != 2:
        raise ValueError(f"glTF version {version}; only version 2 is supported")
    if length != len(data):
        raise ValueError(
            f"the file says it is {length} bytes but {len(data)} arrived: the upload was cut short"
        )
    chunk_length, chunk_type = struct.unpack_from("<I4s", data, 12)
    if chunk_type != b"JSON":
        raise ValueError("the first chunk is not the JSON scene description")
    if 20 + chunk_length > len(data):
        raise ValueError("the JSON chunk runs past the end of the file")
    try:
        json.loads(data[20 : 20 + chunk_length])
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"the scene description is not valid JSON: {exc}") from exc
