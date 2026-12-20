"""GLB container reading/writing and the maths of fitting a model to a product's real size.

Fitting is LOSSLESS: the file's meshes, materials and textures are kept byte for byte. One new root
node is added whose matrix turns, floors, centres and scales the whole scene. A viewer (three.js,
Naqshkaar) applies node matrices, so the product appears at its real size, standing on y = 0.

Convention (glTF): +Y up, X = width (left-right), Z = depth (front-back), front faces +Z. Metres.
"""

from __future__ import annotations

import io
import json
import math
import struct
from dataclasses import dataclass

import numpy as np
from PIL import Image

AXES = ("width", "height", "depth")  # x, y, z


def tolerance_m(expected: float, min_tol: float = 0.005, rel_tol: float = 0.01) -> float:
    """Each extent must be within max(5 mm, 1 %) of the product's dimension."""
    return max(min_tol, rel_tol * expected)


# ---------------------------------------------------------------------------- GLB container


def read_glb(data: bytes) -> tuple[dict, bytes | None]:
    """(glTF JSON, binary chunk). Raises ValueError for anything that is not a valid GLB 2.0."""
    if len(data) < 20:
        raise ValueError("file too small to be a GLB")
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF":
        raise ValueError("not a GLB file")
    if version != 2:
        raise ValueError(f"glTF version {version}; 2 is required")
    if length != len(data):
        raise ValueError("the GLB length header does not match the file size")
    offset, gltf, binary = 12, None, None
    while offset + 8 <= length:
        chunk_length, chunk_type = struct.unpack_from("<I4s", data, offset)
        offset += 8
        chunk = data[offset : offset + chunk_length]
        if chunk_type == b"JSON":
            gltf = json.loads(chunk.decode("utf-8").rstrip(" \x00"))
        elif chunk_type == b"BIN\x00" and binary is None:
            binary = bytes(chunk)
        offset += chunk_length
    if gltf is None:
        raise ValueError("the GLB has no JSON chunk")
    return gltf, binary


def write_glb(gltf: dict, binary: bytes | None) -> bytes:
    payload = json.dumps(gltf, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    payload += b" " * (-len(payload) % 4)
    body = struct.pack("<I4s", len(payload), b"JSON") + payload
    if binary is not None:
        padded = binary + b"\x00" * (-len(binary) % 4)
        body += struct.pack("<I4s", len(padded), b"BIN\x00") + padded
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


def copy_of(gltf: dict) -> dict:
    return json.loads(json.dumps(gltf))


def texture_image(gltf: dict, reference: dict | None) -> int | None:
    """The picture behind a material's texture, as an index into `images`."""
    if not reference:
        return None
    return gltf["textures"][reference["index"]].get("source")


def image_bytes(gltf: dict, binary: bytes, index: int) -> bytes:
    view = gltf["bufferViews"][gltf["images"][index]["bufferView"]]
    start = view.get("byteOffset", 0)
    return binary[start : start + view["byteLength"]]


def _append(gltf: dict, binary: bytes, data: bytes, **about: int) -> tuple[bytes, int]:
    """More data at the end of the file; what was there stays where it is. Changes `gltf`: give it a copy."""
    start = len(binary) + (-len(binary) % 4)
    gltf["bufferViews"].append({"buffer": 0, "byteOffset": start, "byteLength": len(data), **about})
    gltf["buffers"][0]["byteLength"] = start + len(data)
    return binary.ljust(start, b"\x00") + data, len(gltf["bufferViews"]) - 1


def set_image(gltf: dict, binary: bytes, index: int, picture: Image.Image) -> bytes:
    """Image `index` of this (copied) file replaced by a picture, as PNG: nothing is lost."""
    buffer = io.BytesIO()
    picture.save(buffer, "PNG", compress_level=3)
    binary, view = _append(gltf, binary, buffer.getvalue())
    gltf["images"][index].update(bufferView=view, mimeType="image/png")
    return binary


_COMPONENT = {5121: np.uint8, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def read_accessor(gltf: dict, binary: bytes, index: int) -> np.ndarray:
    """Plain (unpacked) numbers: (count, width), or (count,) for a scalar."""
    accessor = gltf["accessors"][index]
    view = gltf["bufferViews"][accessor["bufferView"]]
    kind, width = np.dtype(_COMPONENT[accessor["componentType"]]), _WIDTH[accessor["type"]]
    start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    step = view.get("byteStride") or kind.itemsize * width
    count = accessor["count"]
    raw = np.frombuffer(binary, np.uint8, (count - 1) * step + kind.itemsize * width, start)
    rows = np.lib.stride_tricks.as_strided(raw, (count, kind.itemsize * width), (step, 1))
    out = np.ascontiguousarray(rows).view(kind).reshape(count, width)
    return out[:, 0] if width == 1 else out


def add_indices(gltf: dict, binary: bytes, faces: np.ndarray) -> tuple[bytes, int]:
    """A new list of triangles for vertices that are there already. Changes `gltf`: give it a copy."""
    data = np.ascontiguousarray(faces, dtype=np.uint32).tobytes()
    binary, view = _append(gltf, binary, data, target=34963)
    gltf["accessors"].append({"bufferView": view, "componentType": 5125, "count": int(faces.size), "type": "SCALAR"})
    return binary, len(gltf["accessors"]) - 1


def external_resources(gltf: dict) -> list[str]:
    """Anything the file does not carry inside itself (a viewer elsewhere could not load it)."""
    problems = []
    for i, buffer in enumerate(gltf.get("buffers", [])):
        uri = buffer.get("uri")
        if uri and not uri.startswith("data:"):
            problems.append(f"buffer {i} points to '{uri}'")
    for i, image in enumerate(gltf.get("images", [])):
        uri = image.get("uri")
        if uri and not uri.startswith("data:"):
            problems.append(f"image {i} points to '{uri}'")
        if not uri and "bufferView" not in image:
            problems.append(f"image {i} has no data")
    return problems


def wrap_scene(gltf: dict, matrix: np.ndarray, name: str = "naqshkaar_fit") -> dict:
    """A copy of `gltf` whose default scene has ONE root node carrying `matrix` (4x4, row-major),
    with the scene's previous roots as its children. Nothing else changes."""
    out = json.loads(json.dumps(gltf))
    nodes = out.setdefault("nodes", [])
    scenes = out.get("scenes")
    if not scenes:
        children = {c for n in nodes for c in n.get("children", [])}
        scenes = out["scenes"] = [{"nodes": [i for i in range(len(nodes)) if i not in children]}]
    index = out.get("scene", 0)
    roots = list(scenes[index].get("nodes", []))
    nodes.append({
        "name": name,
        "matrix": [float(x) for x in np.asarray(matrix, dtype=float).T.flatten()],  # column-major
        "children": roots,
    })  # fmt: skip
    scenes[index]["nodes"] = [len(nodes) - 1]
    out["scene"] = index
    return out


# ---------------------------------------------------------------------------- fitting maths


def yaw_matrix(degrees: int) -> np.ndarray:
    """Turn about +Y by a multiple of 90 degrees (exact: no rounding noise)."""
    quarter = (degrees // 90) % 4
    c, s = [(1, 0), (0, 1), (-1, 0), (0, -1)][quarter]
    m = np.eye(4)
    m[0, 0], m[0, 2], m[2, 0], m[2, 2] = c, s, -s, c
    return m


def turned_bounds(lo: np.ndarray, hi: np.ndarray, degrees: int) -> tuple[np.ndarray, np.ndarray]:
    """Bounds after a quarter-turn yaw. An axis-aligned box stays axis-aligned, so this is exact."""
    corners = np.array([[x, y, z, 1.0] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    turned = (corners @ yaw_matrix(degrees).T)[:, :3]
    return turned.min(axis=0), turned.max(axis=0)


def auto_quarter_turn(extent_x: float, extent_z: float, width: float, depth: float) -> int:
    """90 if turning the model makes its footprint match the product's (wide side along X), else 0.
    Front and back cannot be told apart from a footprint: a person turns 180 if needed."""
    if min(extent_x, extent_z, width, depth) <= 0:
        return 0
    target = math.log(width / depth)
    if abs(target) < 0.05:  # square-ish: no evidence either way
        return 0
    native = math.log(extent_x / extent_z)
    return 90 if abs(native + target) < abs(native - target) else 0


def best_quarter_turn(lo: np.ndarray, hi: np.ndarray, *, width: float, depth: float, height: float) -> int:
    """The quarter turn that needs the least stretching. Too close to call (a square footprint): none."""
    straight = plan_fit(lo, hi, width=width, depth=depth, height=height, yaw_deg=0).distortion
    turned = plan_fit(lo, hi, width=width, depth=depth, height=height, yaw_deg=90).distortion
    return 90 if turned < straight * 0.98 else 0


@dataclass
class FitPlan:
    matrix: np.ndarray  # row-major 4x4: yaw, then floor/centre, then scale
    factors: dict[str, float]  # per axis: even * correction
    distortion: float  # max(factor) / min(factor): 1.0 = proportions already right
    yaw_deg: int
    even: float  # the same scale on every axis, as close to the product as possible
    correction: dict[str, float]  # what is left per axis to reach the exact listed size


def plan_fit(lo: np.ndarray, hi: np.ndarray, *, width: float, depth: float, height: float, yaw_deg: int) -> FitPlan:
    tlo, thi = turned_bounds(lo, hi, yaw_deg)
    extent = thi - tlo
    if (extent <= 1e-9).any():
        raise ValueError("the model is flat on at least one axis")
    centre = (tlo + thi) / 2.0
    translate = np.eye(4)
    translate[:3, 3] = [-centre[0], -tlo[1], -centre[2]]
    sx, sy, sz = width / extent[0], height / extent[1], depth / extent[2]
    scale = np.diag([sx, sy, sz, 1.0])
    factors = {"width": float(sx), "height": float(sy), "depth": float(sz)}
    even = math.sqrt(max(factors.values()) * min(factors.values()))  # shares the stretch over both ends
    return FitPlan(
        scale @ translate @ yaw_matrix(yaw_deg),
        factors,
        float(max(factors.values()) / min(factors.values())),
        yaw_deg % 360,
        even,
        {axis: factor / even for axis, factor in factors.items()},
    )


def without_metal(gltf: dict) -> dict:
    """A copy whose materials are not metal. Nothing else changes: colours, roughness and textures stay."""
    out = json.loads(json.dumps(gltf))
    for material in out.get("materials", []):
        material.setdefault("pbrMetallicRoughness", {})["metallicFactor"] = 0.0
    return out


PACKED = {"KHR_draco_mesh_compression", "EXT_meshopt_compression", "KHR_mesh_quantization", "EXT_texture_webp"}


def is_packed(gltf: dict) -> bool:
    """Compressed in a way trimesh cannot read: it has to be unpacked before it can be measured."""
    return bool(PACKED & set(gltf.get("extensionsUsed", [])))


def floor_and_centre(lo: np.ndarray, hi: np.ndarray, yaw_deg: int) -> np.ndarray:
    """Without a size to scale to: still stand the model on the floor, centred, turned."""
    tlo, thi = turned_bounds(lo, hi, yaw_deg)
    centre = (tlo + thi) / 2.0
    translate = np.eye(4)
    translate[:3, 3] = [-centre[0], -tlo[1], -centre[2]]
    return translate @ yaw_matrix(yaw_deg)
