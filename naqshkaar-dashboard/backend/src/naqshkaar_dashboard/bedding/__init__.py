"""A made bed: finds the mattress of a fitted bed model and lays a duvet and pillows on it (kit.npz, made once by
naqshkaar-dashboard/bedding/make_kit.py).

The stores' real photos show a bare mattress, and their dressed ones are mostly made by an AI. So the bed's shape comes from
the real photo and the bedding from here. It is only for looks: it is in the app's file alone, under names of its own, and the
file says so (`asset.extras.shown_with`).

The frame is the fitted file's: metres, x across the bed, y up from the floor, z from the headboard to the foot, 0 in the
middle. Everything stays inside the product's listed size.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from scipy import ndimage

from naqshkaar_dashboard import mesh

HERE = Path(__file__).resolve().parent
COLOURS = {"white": "#f4f1ea", "cream": "#eadfc8", "grey": "#b7b5b0", "sage": "#a7b196", "dusty_blue": "#93a7b8"}
SHOWN_WITH = "bedding"
LOWEST, HIGHEST = 0.25, 0.85  # where the top of a mattress can be
CELL = 0.02
EVEN = 0.035  # a mattress may be this uneven
KIT_COVERS, KIT_ROUND = 1.42, 0.045  # make_kit.py
WEAVE_M = 0.27  # so large is the piece of linen in linen.webp
WALL = 0.002  # kept free inside the listed size
LEAST_OUT, MOST_OUT = 0.03, 0.045  # the duvet needs this much room beside the mattress to hang down, and takes no more
TUCK = 0.004  # where it cannot hang down, its edge goes so far into the mattress: a clean line


@dataclass(frozen=True)
class Mattress:
    """The top of the mattress: a rectangle at one height."""

    left: float
    right: float
    back: float  # towards the headboard
    front: float
    top: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def length(self) -> float:
        return self.front - self.back


@dataclass(frozen=True)
class Look:
    colour: str = "white"  # one of COLOURS, or #rrggbb
    pillows: int = 2  # 0, 2 or 4
    add_mattress: bool = False  # the photo shows only the frame: the rectangle is what it lies on


class NoMattress(ValueError):
    """There is no large flat area at the height of a mattress."""


# ------------------------------------------------------------------------------ finding the mattress


def heights(points: np.ndarray, normals: np.ndarray, size: tuple[float, float]) -> np.ndarray:
    """The bed from above: the highest upward surface in every cell of 2 cm (rows along z, columns along x), or nan."""
    cols, rows = max(1, round(size[0] / CELL)), max(1, round(size[1] / CELL))
    c = np.clip(((points[:, 0] + size[0] / 2) / CELL).astype(int), 0, cols - 1)
    r = np.clip(((points[:, 2] + size[1] / 2) / CELL).astype(int), 0, rows - 1)
    out = np.full(rows * cols, -np.inf)
    np.maximum.at(out, r * cols + c, points[:, 1])
    out[~np.isfinite(out)] = np.nan
    return out.reshape(rows, cols)


def find(points: np.ndarray, normals: np.ndarray, size: tuple[float, float]) -> Mattress:
    """The largest flat area between 0.25 and 0.85 m, seen from above. `points` lie evenly on the fitted model."""
    field = heights(points, normals, size)
    seen = field[np.isfinite(field)]
    best: tuple[int, float, np.ndarray] | None = None
    for height in np.arange(LOWEST, HIGHEST + 0.001, 0.01):
        if ((seen > height - EVEN) & (seen < height + EVEN)).sum() < 400:
            continue
        flat = np.abs(np.nan_to_num(field, nan=-9.0) - height) < EVEN
        flat = ndimage.binary_opening(ndimage.binary_closing(np.pad(flat, 3), iterations=2)[3:-3, 3:-3], iterations=2)
        label, count = ndimage.label(flat)
        if not count:
            continue
        largest = int(np.argmax(ndimage.sum_labels(flat, label, range(1, count + 1)))) + 1
        mine = label == largest
        if best is None or mine.sum() > best[0]:
            best = int(mine.sum()), float(height), mine
    if best is None or best[0] * CELL * CELL < 0.5:
        raise NoMattress("No mattress was found: set its height and its edges yourself, or add one")
    mine = best[2]
    across, along = mine.mean(axis=0) / max(mine.any(axis=1).mean(), 1e-9), mine.mean(axis=1) / max(mine.any(axis=0).mean(), 1e-9)
    cols, rows = np.flatnonzero(across > 0.5), np.flatnonzero(along > 0.5)
    if not len(cols) or not len(rows):
        raise NoMattress("No mattress was found: set its height and its edges yourself, or add one")
    top = float(np.percentile(field[mine], 80))
    back = _under_the_pillows(field, int(rows[0]), slice(int(cols[0]), int(cols[-1]) + 1), top)
    return Mattress(
        round(cols[0] * CELL - size[0] / 2, 3), round((cols[-1] + 1) * CELL - size[0] / 2, 3),
        round(back * CELL - size[1] / 2, 3), round((rows[-1] + 1) * CELL - size[1] / 2, 3), round(top, 3),
    )  # fmt: skip


def _under_the_pillows(field: np.ndarray, row: int, cols: slice, top: float) -> int:
    """The mattress goes on under pillows that are part of the model, up to the headboard."""
    while row > 0:
        line = field[row - 1, cols]
        if not np.isfinite(line).any() or np.nanmedian(line) > top + 0.3 or np.nanmedian(line) < top - 0.08:
            break
        row -= 1
    return row


def has_pillows(points: np.ndarray, m: Mattress) -> bool:
    """Something soft lies on the mattress already: the photo showed a made bed."""
    on = points[(points[:, 0] > m.left + 0.1) & (points[:, 0] < m.right - 0.1) & (points[:, 2] > m.back + 0.12)
                & (points[:, 2] < m.back + 0.6)]  # fmt: skip
    if not len(on):
        return False
    high = (on[:, 1] > m.top + 0.07) & (on[:, 1] < m.top + 0.6)
    return bool(high.mean() > 0.12)


@dataclass(frozen=True)
class Room:
    """How far the duvet may hang down and stand out on one side."""

    drop: float  # 0: it cannot hang down here
    out: float
    rim: float = 0.0  # so much higher than the mattress is its edge, or the rail right at it


def room_around(points: np.ndarray, m: Mattress, size: tuple[float, float]) -> dict[str, Room]:
    """What stands beside the mattress: a low rail (the duvet hangs down to it), a high one (it ends there) or nothing."""
    out = {}
    for side, axis, edge, sign, limit in (("left", 0, m.left, -1, size[0] / 2), ("right", 0, m.right, 1, size[0] / 2),
                                          ("front", 2, m.front, 1, size[1] / 2)):  # fmt: skip
        free = max(0.0, limit - sign * edge - WALL)
        other, low, high = (2, m.back + 0.5, m.front - 0.1) if axis == 0 else (0, m.left + 0.1, m.right - 0.1)
        beside = sign * (points[:, axis] - edge)
        near = points[(beside > 0.012) & (beside < 0.08) & (points[:, other] > low) & (points[:, other] < high)]
        rail = float(np.percentile(near[:, 1], 97)) if len(near) > 30 else 0.12
        drop = float(np.clip(m.top - rail - 0.004, 0.0, 0.30))
        # a footboard, or a rail higher than the mattress: the duvet ends before it
        wall = beside[(points[:, 1] > m.top + 0.01) & (beside > 0.004) & (points[:, other] > low) & (points[:, other] < high)]
        if len(wall) > 30:
            free = min(free, max(0.0, float(np.percentile(wall, 3)) - 0.004))
        edge_of_it = points[(np.abs(beside + 0.02) < 0.02) & (np.abs(points[:, 1] - m.top) < 0.04) & (points[:, other] > low)
                            & (points[:, other] < high)]  # fmt: skip
        rim = max(0.0, float(np.percentile(edge_of_it[:, 1], 90)) - m.top) if len(edge_of_it) > 30 else 0.0
        hangs = free >= LEAST_OUT and drop >= 0.03
        out[side] = Room(drop, float(min(free, MOST_OUT)), rim) if hangs else Room(0.0, 0.0, rim)
    if min(out["left"].drop, out["right"].drop) == 0.0:  # a duvet that hangs down on one side only looks forgotten
        out |= {side: Room(0.0, 0.0, out[side].rim) for side in ("left", "right")}
    drop = min(out["left"].drop, out["right"].drop)
    return {**out, "left": replace(out["left"], drop=drop), "right": replace(out["right"], drop=drop)}


def headboard(points: np.ndarray, m: Mattress) -> float | None:
    """Where the front of the headboard is, above the mattress. None: there is none to lean on."""
    behind = points[(points[:, 1] > m.top + 0.12) & (points[:, 1] < m.top + 0.55) & (points[:, 2] < m.back + 0.22)
                    & (points[:, 0] > m.left + 0.1) & (points[:, 0] < m.right - 0.1)]  # fmt: skip
    if len(behind) < 60 or np.ptp(behind[:, 0]) < 0.5 * m.width:
        return None
    return float(np.percentile(behind[:, 2], 98))


# ------------------------------------------------------------------------------ laying it


@dataclass
class Part:
    name: str
    points: np.ndarray
    normals: np.ndarray
    uv: np.ndarray
    faces: np.ndarray
    colour: str
    light: np.ndarray | None = None  # darker in the folds


@lru_cache(maxsize=1)
def _kit() -> dict[str, np.ndarray]:
    with np.load(HERE / "kit.npz") as found:
        return {k: found[k] for k in found.files}


def hex_colour(value: str) -> str:
    found = COLOURS.get(value, value).lower()
    if len(found) != 7 or found[0] != "#" or any(c not in "0123456789abcdef" for c in found[1:]):
        raise ValueError(f"“{value}” is no colour")
    return found


def _mixed(colour: str, other: str, share: float) -> str:
    a, b = (np.array([int(c[i : i + 2], 16) for i in (1, 3, 5)]) for c in (colour, other))
    return "#" + "".join(f"{round(v):02x}" for v in a * (1 - share) + b * share)


def _normals(p: np.ndarray, faces: np.ndarray) -> np.ndarray:
    n = np.zeros_like(p)
    f = np.cross(p[faces[:, 1]] - p[faces[:, 0]], p[faces[:, 2]] - p[faces[:, 0]])
    for k in range(3):
        np.add.at(n, faces[:, k], f)
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)


def _duvet(m: Mattress, around: dict[str, Room], colour: str) -> list[Part]:
    kit = _kit()
    names = [k.split(".")[0] for k in kit if k.endswith(".cuff")]
    widths = dict(zip(names, kit["widths"], strict=False))
    name = min(widths, key=lambda k: abs(float(widths[k]) - m.width))
    p, faces, cuff = kit[f"{name}.points"].astype(float).copy(), kit[f"{name}.faces"].astype(int), kit[f"{name}.cuff"]
    half = float(widths[name]) / 2
    inset = {side: 0.0 if room.drop else 0.012 for side, room in around.items()}
    m = replace(m, left=m.left + inset["left"], right=m.right - inset["right"], front=m.front - inset["front"])
    around = {side: room if room.drop else Room(TUCK - room.rim, 0.0) for side, room in around.items()}
    start = m.back + np.clip(0.27 * m.length, 0.4, 0.58)  # the pillows lie before it
    # on top: stretched to the mattress. Beyond its edges: as far out and down as there is room
    side = np.where(p[:, 0] < 0, -1, 1)
    over_x, over_z = np.maximum(np.abs(p[:, 0]) - half, 0), np.maximum(p[:, 2] - KIT_COVERS, 0)
    most_x, most_z = max(float(over_x.max()), 1e-6), max(float(over_z.max()), 1e-6)
    out_x = np.where(p[:, 0] < 0, around["left"].out, around["right"].out)
    inside = np.minimum(np.abs(p[:, 0]), half) * (m.width / 2 / half)
    x = side * (inside + over_x * np.minimum(1, out_x / most_x))
    z = start + np.minimum(p[:, 2], KIT_COVERS) * ((m.front - start) / KIT_COVERS) + over_z * min(1, around["front"].out / most_z)
    # how far down: each hanging point belongs to the side it hangs from, a corner to both
    to_side, to_front = over_x / most_x, over_z / most_z
    share = np.where(to_side + to_front > 0, to_side / np.maximum(to_side + to_front, 1e-9), 0.5)
    drop_side = np.where(p[:, 0] < 0, around["left"].drop, around["right"].drop)
    drop = share * drop_side + (1 - share) * around["front"].drop
    drop = np.where(over_x + over_z > 0, np.minimum(drop, np.maximum(drop_side * (over_x > 0), around["front"].drop * (over_z > 0))), np.maximum(drop_side, around["front"].drop))
    deepest = -float(p[:, 1].min())
    y = np.where(p[:, 1] < 0, p[:, 1] * np.minimum(1, drop / deepest), p[:, 1]) + m.top
    points = np.stack([(m.left + m.right) / 2 + x, y, z], axis=1)
    uv = kit[f"{name}.uv"].astype(float) * [m.width / 2 / half, (m.front - start) / KIT_COVERS] / WEAVE_M
    normals, light = _normals(points, faces), kit[f"{name}.light"].astype(float)
    white = hex_colour("white")
    plain = _mixed(colour, white, 1.0) if _far_from_white(colour) else _mixed(white, "#cfc6b4", 0.35)
    out = []
    for part, mine, shade in (("bedding duvet", ~cuff, colour), ("bedding duvet fold", cuff, plain)):
        used, back = np.unique(faces[mine], return_inverse=True)
        out.append(Part(part, points[used], normals[used], uv[used], back.reshape(-1, 3), shade, light[used]))
    return out


def _far_from_white(colour: str) -> bool:
    return min(int(colour[i : i + 2], 16) for i in (1, 3, 5)) < 225


def _pillows(m: Mattress, count: int, board: float | None, limit: tuple[float, float], height: float, colour: str) -> list[Part]:
    kit, out = _kit(), []
    columns = 1 if m.width < 1.2 else 2
    rows = max(1, count // columns) if count else 0
    room = m.width / columns
    base = board if board is not None else m.back + 0.02
    behind: dict[int, np.ndarray] = {}  # the pillow of the row before, by column
    for row in range(rows):
        lean = np.radians(72 - 14 * row if board is not None else 9)  # from lying flat to standing up
        for column in range(columns):
            n = row * columns + column
            p = kit[f"pillow{n % 2}.points"].astype(float).copy()
            if n % 2:
                p[:, 0] *= -1  # not the same pillow twice
            faces = kit[f"pillow{n % 2}.faces"].astype(int)
            faces = faces[:, ::-1] if n % 2 else faces
            size = np.ptp(p, axis=0)
            wide = float(np.clip((room - 0.03) / size[0], 0.7, 1.18))
            tall = float(np.clip((height - WALL - m.top) / (size[1] * np.sin(lean) + size[2]), 0.55, 1.0)) if board is not None else 1.0
            p *= [wide, tall, min(1.0, wide)]
            # its thickness looks to the foot, its height up; then it leans back
            c, s = np.cos(lean), np.sin(lean)
            turned = np.stack([p[:, 0], p[:, 1] * s + p[:, 2] * c, -p[:, 1] * c + p[:, 2] * s], axis=1)
            turned[:, 1] += m.top - turned[:, 1].min() - 0.008  # it sinks in a little
            turned[:, 2] += base - turned[:, 2].min() + 0.004
            turned[:, 0] += m.left + room * (column + 0.5) + (0.006 if n % 2 else -0.004)
            if column in behind:
                turned[:, 2] += _until_it_touches(behind[column], turned)
            behind[column] = turned
            shade = colour if rows > 1 and row == 0 else hex_colour("white")
            out.append(Part(f"bedding pillow {n + 1}", turned, _normals(turned, faces),
                            kit[f"pillow{n % 2}.uv"].astype(float) / WEAVE_M, faces, shade, kit[f"pillow{n % 2}.light"].astype(float)))  # fmt: skip
    return out


def _until_it_touches(behind: np.ndarray, front: np.ndarray) -> float:
    """How far a pillow moves towards the foot until it only leans on the one behind it. They press into each other a
    little, as pillows do."""
    cell, need = 0.06, []
    keys = [np.round(p[:, :2] / cell).astype(int) for p in (behind, front)]
    ends: dict[tuple[int, int], float] = {}
    for key, z in zip(map(tuple, keys[0]), behind[:, 2], strict=True):
        ends[key] = max(ends.get(key, -np.inf), float(z))
    for key, z in zip(map(tuple, keys[1]), front[:, 2], strict=True):
        if key in ends:
            need.append(ends[key] - float(z))
    return float(np.percentile(need, 97)) - 0.025 if need else 0.0


ADDED_M = 0.2  # as thick as the added mattress is


def _mattress(m: Mattress) -> Part:
    kit = _kit()
    radius = np.array([0.05, 0.028, 0.05])
    p = kit["mattress.points"].astype(float) * [m.width, ADDED_M, m.length] + kit["mattress.round"].astype(float) * radius
    p += [(m.left + m.right) / 2, m.top, (m.back + m.front) / 2]
    faces = kit["mattress.faces"].astype(int)
    return Part("bedding mattress", p, _normals(p, faces), p[:, [0, 2]] / WEAVE_M, faces, hex_colour("white"))


def dress(points: np.ndarray, size: tuple[float, float, float], m: Mattress, look: Look) -> list[Part]:
    """The bedding for this bed. `size`: the listed width, depth and height in metres; nothing leaves that box."""
    if look.pillows not in (0, 2, 4):
        raise ValueError("No pillows, two or four")
    colour = hex_colour(look.colour)
    half = size[0] / 2 - WALL, size[1] / 2 - WALL
    m = replace(m, left=max(m.left, -half[0]), right=min(m.right, half[0]), back=max(m.back, -half[1]), front=min(m.front, half[1]))
    if m.width < 0.6 or m.length < 1.0:
        raise ValueError("The mattress is too small: move its edges")
    out: list[Part] = []
    if look.add_mattress:
        out.append(_mattress(m))
        m = replace(m, top=m.top + ADDED_M)
    if m.top + 0.08 > size[2]:
        raise ValueError("There is no room for bedding under the listed height")
    around = room_around(points, m, size[:2])
    out += _duvet(m, around, colour)
    out += _pillows(m, look.pillows, headboard(points, m), half, size[2], colour)
    top = size[2] - WALL
    for part in out:  # the last word: inside the listed size
        part.points = np.clip(part.points, [-half[0], 0, -half[1]], [half[0], top, half[1]])
    return out


# ------------------------------------------------------------------------------ writing it


def _linear(colour: str) -> list[float]:
    c = np.array([int(colour[i : i + 2], 16) for i in (1, 3, 5)]) / 255
    found = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    weave = ((232 / 255 + 0.055) / 1.055) ** 2.4 / 0.84  # the linen's own brightness; and no cloth throws all light back
    return [round(float(v), 4) for v in np.clip(found / weave, 0, 1)]


def write(parts: list[Part]) -> bytes:
    """The bedding alone as a GLB: one named node per piece."""
    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "naqshkaar bedding", "extras": {"shown_with": [SHOWN_WITH]}},
        "extensionsUsed": ["EXT_texture_webp"], "extensionsRequired": ["EXT_texture_webp"],
        "scene": 0, "scenes": [{"nodes": list(range(len(parts)))}], "nodes": [], "meshes": [], "materials": [], "accessors": [],
        "bufferViews": [], "samplers": [{"wrapS": 10497, "wrapT": 10497, "minFilter": 9987, "magFilter": 9729}],
        "textures": [{"sampler": 0, "extensions": {"EXT_texture_webp": {"source": 0}}}], "images": [], "buffers": [{}],
    }  # fmt: skip
    chunks: list[bytes] = []
    length = 0

    def view(data: bytes, **about: int) -> int:
        nonlocal length
        pad = -length % 4
        chunks.append(b"\x00" * pad + data)
        gltf["bufferViews"].append({"buffer": 0, "byteOffset": length + pad, "byteLength": len(data), **about})
        length += pad + len(data)
        return len(gltf["bufferViews"]) - 1

    def accessor(data: bytes, count: int, kind: str, component: int, target: int, **about: Any) -> int:
        gltf["accessors"].append({"bufferView": view(data, target=target), "count": count, "type": kind, "componentType": component, **about})
        return len(gltf["accessors"]) - 1

    gltf["images"].append({"mimeType": "image/webp", "bufferView": view((HERE / "linen.webp").read_bytes()), "name": "linen"})
    shades: dict[str, int] = {}
    for part in parts:
        if part.colour not in shades:
            shades[part.colour] = len(gltf["materials"])
            gltf["materials"].append({
                "name": f"bedding {part.colour}", "doubleSided": True,
                "pbrMetallicRoughness": {"baseColorFactor": [*_linear(part.colour), 1.0], "baseColorTexture": {"index": 0},
                                         "metallicFactor": 0.0, "roughnessFactor": 0.95},
            })  # fmt: skip
        points = part.points.astype(np.float32)
        n = len(points)
        light = np.ones(n) if part.light is None else part.light
        shade = np.repeat(np.clip(light, 0, 1).astype(np.float32)[:, None], 3, axis=1)
        gltf["meshes"].append({"name": part.name, "primitives": [{
            "attributes": {
                "POSITION": accessor(points.tobytes(), n, "VEC3", 5126, 34962, min=points.min(axis=0).tolist(), max=points.max(axis=0).tolist()),
                "NORMAL": accessor(part.normals.astype(np.float32).tobytes(), n, "VEC3", 5126, 34962),
                "TEXCOORD_0": accessor(part.uv.astype(np.float32).tobytes(), n, "VEC2", 5126, 34962),
                "COLOR_0": accessor(shade.tobytes(), n, "VEC3", 5126, 34962),
            },
            "indices": accessor(part.faces.astype(np.uint16).tobytes(), int(part.faces.size), "SCALAR", 5123, 34963),
            "material": shades[part.colour],
        }]})  # fmt: skip
        gltf["nodes"].append({"name": part.name, "mesh": len(gltf["meshes"]) - 1})
    gltf["buffers"][0]["byteLength"] = length
    return mesh.write_glb(gltf, b"".join(chunks))


def as_json(m: Mattress) -> dict[str, float]:
    return asdict(m)


__all__ = ["COLOURS", "HIGHEST", "LOWEST", "SHOWN_WITH", "Look", "Mattress", "NoMattress", "Part", "as_json", "dress", "find",
           "has_pillows", "headboard", "heights", "hex_colour", "room_around", "write"]  # fmt: skip
