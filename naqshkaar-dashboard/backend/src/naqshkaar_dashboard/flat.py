"""Rugs, mirrors and pictures, made exactly from their listed size and a straightened photo. No AI.

The photo is straightened from four corners (found on the cut-out, or set by a person), so the product's own edges become
the model's edges. Anything that is not a full rectangle (a round rug) keeps its outline through transparency.
"""

from __future__ import annotations

import io

import numpy as np
from PIL import Image

from naqshkaar_dashboard import mesh

FLAT = frozenset({"rug", "mirror", "wall_art"})
TEXTURE_PX = 2048

Corners = list[tuple[float, float]]  # top-left, top-right, bottom-right, bottom-left; 0..1 of the picture


def find_corners(mask: Image.Image) -> Corners:
    """The four corners of the product on its mask: the points furthest out along the two diagonals. A round product
    has none, so its upright box is used instead."""
    alpha = np.asarray(mask.convert("L")) > 127
    ys, xs = np.nonzero(alpha)
    if len(xs) < 50:
        raise ValueError("the mask is empty")
    h, w = alpha.shape
    plus, minus = xs + ys, xs - ys
    index = [plus.argmin(), minus.argmax(), plus.argmax(), minus.argmin()]
    quad = np.array([(xs[i] + 0.5, ys[i] + 0.5) for i in index], dtype=float)
    x, y = quad[:, 0], quad[:, 1]
    area = 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))
    if area < 0.9 * len(xs):  # the product bulges out of its own corners: round or oval
        quad = np.array([(xs.min(), ys.min()), (xs.max() + 1, ys.min()), (xs.max() + 1, ys.max() + 1),
                         (xs.min(), ys.max() + 1)], dtype=float)  # fmt: skip
    return [(float(px / w), float(py / h)) for px, py in quad]


def check_corners(corners: object) -> Corners:
    """Corners from a request: four points inside the picture, in order, around a convex shape."""
    if not isinstance(corners, list) or len(corners) != 4:
        raise ValueError("four corners are needed")
    points = np.array(corners, dtype=float)
    if points.shape != (4, 2) or not np.isfinite(points).all() or points.min() < -0.01 or points.max() > 1.01:
        raise ValueError("every corner is two numbers between 0 and 1")
    side = np.roll(points, -1, axis=0) - points
    following = np.roll(side, -1, axis=0)
    turn = side[:, 0] * following[:, 1] - side[:, 1] * following[:, 0]
    if not (turn > 1e-5).all():
        raise ValueError("the corners must go top left, top right, bottom right, bottom left")
    return [(float(x), float(y)) for x, y in points]


def straighten(picture: Image.Image, corners: Corners, aspect: float) -> Image.Image:
    """The part of `picture` inside `corners`, seen straight on, with width / height = `aspect`."""
    source = np.array(corners) * np.array(picture.size)
    widest = max(np.linalg.norm(source[1] - source[0]), np.linalg.norm(source[2] - source[3]))
    tallest = max(np.linalg.norm(source[3] - source[0]), np.linalg.norm(source[2] - source[1]))
    long_side = int(np.clip(max(widest, tallest), 256, TEXTURE_PX))
    width, height = (long_side, round(long_side / aspect)) if aspect >= 1 else (round(long_side * aspect), long_side)
    width, height = max(8, width), max(8, height)
    target = [(0, 0), (width, 0), (width, height), (0, height)]
    rows, values = [], []
    for (u, v), (x, y) in zip(target, source, strict=True):
        rows += [[u, v, 1, 0, 0, 0, -u * x, -v * x], [0, 0, 0, u, v, 1, -u * y, -v * y]]
        values += [x, y]
    coefficients = np.linalg.solve(np.array(rows, float), np.array(values, float))
    return picture.transform((width, height), Image.Transform.PERSPECTIVE, tuple(coefficients), Image.Resampling.BICUBIC)


def build(kind: str, picture: Image.Image, mask: Image.Image, corners: Corners, *, width: float, depth: float,
          height: float) -> bytes:  # fmt: skip
    """A GLB of exactly width x depth x height metres: +Y up, front +Z, standing on y = 0, centred.

    The photo goes on the top of a rug and on the front of a mirror or picture. The other sides take its edge colour."""
    if min(width, depth, height) <= 0:
        raise ValueError("every side needs a size")
    lying = kind == "rug"
    face_height = depth if lying else height
    rgba = picture.convert("RGB").copy()
    rgba.putalpha(mask.convert("L").resize(picture.size))
    flat = straighten(rgba, corners, width / face_height)
    alpha = np.asarray(flat.getchannel("A"))
    cut = bool((alpha < 128).mean() > 0.03)  # a round rug, an arched mirror
    colour = np.asarray(flat.convert("RGB"))
    inside = colour[alpha >= 128]
    edge = np.concatenate([colour[:4].reshape(-1, 3), colour[-4:].reshape(-1, 3)])
    side = np.median(inside if cut and len(inside) else edge, axis=0)
    w, d, h = width / 2, depth / 2, height
    # corner points: left/right, bottom/top, back/front
    p = {(x, y, z): (x * w, y * h, z * d) for x in (-1, 1) for y in (0, 1) for z in (-1, 1)}
    top = [p[-1, 1, 1], p[1, 1, 1], p[1, 1, -1], p[-1, 1, -1]]
    front = [p[-1, 0, 1], p[1, 0, 1], p[1, 1, 1], p[-1, 1, 1]]
    back = [p[1, 0, -1], p[-1, 0, -1], p[-1, 1, -1], p[1, 1, -1]]
    bottom = [p[-1, 0, -1], p[1, 0, -1], p[1, 0, 1], p[-1, 0, 1]]
    left = [p[-1, 0, -1], p[-1, 0, 1], p[-1, 1, 1], p[-1, 1, -1]]
    right = [p[1, 0, 1], p[1, 0, -1], p[1, 1, -1], p[1, 1, 1]]
    shown, hidden = (top, [front, back, bottom, left, right]) if lying else (front, [top, back, bottom, left, right])
    buffer = io.BytesIO()
    (flat if cut else flat.convert("RGB")).save(buffer, "PNG")
    return _glb(shown, hidden, buffer.getvalue(), side, cut=cut, shiny=kind == "mirror")


def _glb(shown: list, hidden: list, image: bytes, side: np.ndarray, *, cut: bool, shiny: bool) -> bytes:
    """Two meshes: the textured face, and the plain sides (left out behind a cut outline: they would show a box)."""
    parts: list[bytes] = []
    views: list[dict] = []
    accessors: list[dict] = []

    def add(data: bytes, **accessor) -> int:
        offset = sum(len(b) for b in parts)
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data)})
        parts.append(data + b"\x00" * (-len(data) % 4))
        if accessor:
            accessors.append({"bufferView": len(views) - 1, **accessor})
            return len(accessors) - 1
        return len(views) - 1

    def faces(quads: list, uv: bool) -> dict:
        at = np.array(quads, dtype=np.float32).reshape(-1, 4, 3)
        normal = np.cross(at[:, 1] - at[:, 0], at[:, 2] - at[:, 1])
        normal = np.repeat(normal / np.linalg.norm(normal, axis=1, keepdims=True), 4, axis=0).astype(np.float32)
        points = at.reshape(-1, 3)
        order = np.concatenate([np.array([0, 1, 2, 0, 2, 3]) + 4 * i for i in range(len(at))]).astype(np.uint16)
        attributes = {
            "POSITION": add(points.tobytes(), componentType=5126, count=len(points), type="VEC3",
                            min=points.min(axis=0).tolist(), max=points.max(axis=0).tolist()),
            "NORMAL": add(normal.tobytes(), componentType=5126, count=len(points), type="VEC3"),
        }  # fmt: skip
        if uv:
            at_image = np.array([[0, 1], [1, 1], [1, 0], [0, 0]], dtype=np.float32)
            attributes["TEXCOORD_0"] = add(at_image.tobytes(), componentType=5126, count=4, type="VEC2")
        return {"attributes": attributes, "indices": add(order.tobytes(), componentType=5123, count=len(order), type="SCALAR")}

    front = {**faces([shown], True), "material": 0}
    sides = {**faces(hidden, False), "material": 1}
    picture = add(image)
    linear = np.where(side / 255 <= 0.04045, side / 255 / 12.92, ((side / 255 + 0.055) / 1.055) ** 2.4)
    surface = {"metallicFactor": 0.0, "roughnessFactor": 0.25 if shiny else 0.9}
    materials = [
        {"name": "photo", "doubleSided": cut, "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}, **surface},
         **({"alphaMode": "MASK", "alphaCutoff": 0.5} if cut else {})},
        {"name": "sides", "pbrMetallicRoughness": {"baseColorFactor": [*map(float, linear), 0.0 if cut else 1.0], **surface},
         **({"alphaMode": "MASK", "alphaCutoff": 0.5} if cut else {})},
    ]  # fmt: skip
    document = {
        "asset": {"version": "2.0", "generator": "naqshkaar-dashboard flat"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "name": "product"}],
        "meshes": [{"primitives": [front, sides]}], "materials": materials,
        "textures": [{"source": 0, "sampler": 0}], "samplers": [{"wrapS": 33071, "wrapT": 33071}],
        "images": [{"bufferView": picture, "mimeType": "image/png"}],
        "accessors": accessors, "bufferViews": views, "buffers": [{"byteLength": sum(len(b) for b in parts)}],
    }  # fmt: skip
    return mesh.write_glb(document, b"".join(parts))
