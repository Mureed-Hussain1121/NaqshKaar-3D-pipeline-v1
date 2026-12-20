"""Metal and glass, put right in the model's own file. Nothing is guessed from the photo: the store names the material.

Metal: the generator often marks cloth as metal. When the store names no metal, all of it goes (`mesh.without_metal`). When it
names a metal part beside something else ("fabric, steel legs"), the areas that are metal through and through stay and
only the rest is cleaned.

Glass: TRELLIS.2 writes how see-through each spot is into the texture, but its file says that nothing is. When the store
names glass and the texture really is see-through, exactly those faces become transparent; everything else stays solid.
"""

from __future__ import annotations

import io
import re
from typing import Any

import numpy as np
from PIL import Image

from naqshkaar_dashboard import mesh, paint, quality
from naqshkaar_dashboard.cutout import to_lab
from naqshkaar_dashboard.quality import _METAL, Surface

_GLASS = re.compile(r"\b(glass|crystal|acrylic|plexiglass)\b", re.I)
METAL_AREA = 0.6  # this share of an area's points has to be metal for it to be a metal part
METAL_MOST = 0.5  # a "part" that covers more than this of the product is the cloth, marked wrongly
METAL_ALL = 0.9  # where everything is marked as metal, the marks say nothing about any part
SEE_THROUGH = 0.6  # less opaque than this is glass
GLASS_LEAST = 0.01  # of the surface; less is noise


def names_metal_part(material: str | None) -> bool:
    return bool(material and _METAL.search(material))


def names_glass(*texts: str | None) -> bool:
    return any(t and _GLASS.search(t) for t in texts)


def metal_areas(surface: Surface) -> list[np.ndarray]:
    """The colours (Lab) of the parts that are metal through and through. Empty: none can be told apart."""
    lab = to_lab(surface.colour)
    middles = paint.split(lab)
    if not middles or quality.metal_share(surface) > METAL_ALL:
        return []
    distance = np.linalg.norm(lab[:, None] - np.array(middles)[None], axis=2)
    nearest = distance.argmin(axis=1)
    found = []
    for n, middle in enumerate(middles):
        mine = nearest == n
        if mine.mean() <= METAL_MOST and (surface.metallic[mine] > 0.5).mean() >= METAL_AREA:
            found.append(middle)
    return found if len(found) < len(middles) else []


def keep_metal(gltf: dict, binary: bytes, surface: Surface, areas: list[np.ndarray]) -> tuple[dict, bytes]:
    """Metal stays where the paint has one of these colours and goes everywhere else. Only the metal channel changes."""
    gltf = mesh.copy_of(gltf)
    middles = np.array(paint.split(to_lab(surface.colour)))
    metal = np.array([any(np.allclose(m, a) for a in areas) for m in middles])
    done: set[int] = set()
    for material in gltf.get("materials", []):
        pbr = material.setdefault("pbrMetallicRoughness", {})
        colour = mesh.texture_image(gltf, pbr.get("baseColorTexture"))
        rough = mesh.texture_image(gltf, pbr.get("metallicRoughnessTexture"))
        if rough in done:
            continue
        if colour is None or rough is None:  # one value for the whole part
            shown = np.array(pbr.get("baseColorFactor", [1, 1, 1])[:3], dtype=float)
            lab = to_lab(quality._to_srgb(shown)[None])
            if colour is not None:
                with Image.open(io.BytesIO(mesh.image_bytes(gltf, binary, colour))) as picture:
                    lab = np.median(to_lab(np.asarray(picture.convert("RGB").resize((64, 64))).reshape(-1, 3)), axis=0)[None]
            if not metal[np.linalg.norm(lab - middles, axis=1).argmin()]:
                pbr["metallicFactor"] = 0.0
            continue
        done.add(rough)
        with Image.open(io.BytesIO(mesh.image_bytes(gltf, binary, rough))) as picture:
            data = np.asarray(picture.convert("RGB")).copy()
        with Image.open(io.BytesIO(mesh.image_bytes(gltf, binary, colour))) as picture:
            shown = np.asarray(picture.convert("RGB").resize((data.shape[1], data.shape[0]), Image.Resampling.BOX))
        for row in range(0, len(data), 256):
            lab = to_lab(shown[row : row + 256].reshape(-1, 3))
            near = np.linalg.norm(lab[:, None] - middles[None], axis=2).argmin(axis=1)
            part = data[row : row + 256].reshape(-1, 3)
            part[~metal[near], 2] = 0
            data[row : row + 256] = part.reshape(data[row : row + 256].shape)
        binary = mesh.set_image(gltf, binary, rough, Image.fromarray(data))
    return gltf, binary


def see_through_share(surface: Surface) -> float:
    return float((surface.alpha < SEE_THROUGH).mean())


def make_glass(gltf: dict, binary: bytes) -> tuple[dict, bytes, int]:
    """Faces whose texture is see-through get a transparent copy of their material. Also how many faces that were."""
    gltf = mesh.copy_of(gltf)
    pictures: dict[int, np.ndarray] = {}
    glass_of: dict[int, int] = {}
    changed = 0
    for part in gltf.get("meshes", []):
        added: list[dict[str, Any]] = []
        for primitive in part["primitives"]:
            index = primitive.get("material")
            if index is None or gltf["materials"][index].get("alphaMode") == "BLEND" or primitive.get("mode", 4) != 4 or "TEXCOORD_0" not in primitive["attributes"]:
                continue
            image = mesh.texture_image(gltf, gltf["materials"][index].get("pbrMetallicRoughness", {}).get("baseColorTexture"))
            if image is None:
                continue
            if image not in pictures:
                with Image.open(io.BytesIO(mesh.image_bytes(gltf, binary, image))) as picture:
                    pictures[image] = np.asarray(picture.convert("RGBA").getchannel("A"))
            uv = mesh.read_accessor(gltf, binary, primitive["attributes"]["TEXCOORD_0"]).astype(float)
            faces = (mesh.read_accessor(gltf, binary, primitive["indices"]).reshape(-1, 3) if "indices" in primitive
                     else np.arange(len(uv)).reshape(-1, 3))  # fmt: skip
            clear = _opacity(pictures[image], uv[faces]) < SEE_THROUGH
            if not clear.any():
                continue
            changed += int(clear.sum())
            if index not in glass_of:
                glass_of[index] = len(gltf["materials"])
                gltf["materials"].append({**gltf["materials"][index], "alphaMode": "BLEND", "doubleSided": True,
                                          "name": f"{gltf['materials'][index].get('name') or 'material'} (glass)"})  # fmt: skip
            if clear.all():
                primitive["material"] = glass_of[index]
                continue
            glass = {**primitive, "material": glass_of[index]}
            binary, glass["indices"] = mesh.add_indices(gltf, binary, faces[clear])
            binary, primitive["indices"] = mesh.add_indices(gltf, binary, faces[~clear])
            added.append(glass)
        part["primitives"].extend(added)
    return gltf, binary, changed


def _opacity(alpha: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """How opaque each face is, 0 to 1: the mean of its middle and three spots half way to its corners."""
    middle = corners.mean(axis=1, keepdims=True)
    spots = np.concatenate([middle, (corners + middle) / 2], axis=1)  # glTF: v runs down, like the picture's rows
    h, w = alpha.shape
    x = np.clip((np.mod(spots[..., 0], 1.0) * w).astype(int), 0, w - 1)
    y = np.clip((np.mod(spots[..., 1], 1.0) * h).astype(int), 0, h - 1)
    return alpha[y, x].mean(axis=1) / 255
