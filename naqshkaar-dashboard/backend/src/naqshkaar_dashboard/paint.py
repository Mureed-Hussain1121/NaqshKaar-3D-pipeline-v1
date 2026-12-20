"""Colour areas of a model, and a limited correction of its paint towards the photo.

Pure. From the photo's angle (`photo_match.py`) every visible point of the model has a pixel of the photo beside it. The
paint is split into its main colours ("areas": the fabric, the wood, the legs), and for each the photo's typical colour
is taken. A difference can be moved into the texture: every pixel of an area shifts by the same amount, so weave and grain
stay. Nothing is painted from the photo, the photo is never changed, and nothing happens before a person has seen before
and after and said yes.

What keeps it honest: one shift per area and at most `MOST_LIGHT` and `MOST_COLOUR`; light and shade in the photo are
allowed for by taking the middle of all its pixels; an area the photo shows in several colours (a pattern, a shadow's
edge, something in front) gets no offer; and without a good outline match there is no offer at all.
"""

from __future__ import annotations

import io
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage

from naqshkaar_dashboard import mesh
from naqshkaar_dashboard.cutout import to_lab
from naqshkaar_dashboard.photo_match import Match, _photo, visible
from naqshkaar_dashboard.quality import Surface

NEAR = 14.0  # Lab: colours closer than this to an area's middle belong to it
MOST_AREAS = 6
SMALLEST = 0.03  # share of the surface; less is a detail, not an area
MOST_LIGHT = 25.0  # L: the most an area is made lighter or darker
MOST_COLOUR = 18.0  # a and b together
WORTH_IT = 4.0  # a smaller difference is not offered: nobody would see it
UNSURE = 11.0  # spread of the photo's hue inside one area above which nothing is offered
SHADE = 0.75  # a photo that shows this share of the paint's lightness, or more, is explained by its light alone
NEUTRAL, TINTED = 8.0, 14.0  # chroma: paint below the first is white, grey or black; a photo below the second only tints it
MOSTLY = 0.55  # this share of an area's pixels in the photo has to be one colour, light and shade apart
LOOKS = 220  # the photo's longer side while comparing


def split(lab: np.ndarray) -> list[np.ndarray]:
    """The main colours, the largest first: the densest spot in Lab, all that is near it, then again in what is left."""
    left, middles = np.ones(len(lab), bool), []
    while len(middles) < MOST_AREAS and left.sum() >= SMALLEST * len(lab):
        rest = lab[left]
        cells = np.floor(rest / 6).astype(int)
        _, first, count = np.unique(cells, axis=0, return_index=True, return_counts=True)
        middle = rest[first[count.argmax()]]
        for _ in range(8):
            near = np.linalg.norm(rest - middle, axis=1) < NEAR
            middle = rest[near].mean(axis=0)
        taken = np.linalg.norm(lab - middle, axis=1) < NEAR
        if (taken & left).sum() >= SMALLEST * len(lab):
            middles.append(middle)
        left &= ~taken
        if not taken.any():
            break
    return middles


def belongs(lab: np.ndarray, middles: np.ndarray) -> np.ndarray:
    """(pixels, areas): how much each pixel belongs to each area, 0 to 1, with soft borders; at most 1 in total."""
    distance = np.linalg.norm(lab[:, None, :] - middles[None], axis=2)
    weight = np.exp(-0.5 * (distance / (NEAR * 0.6)) ** 2)
    return weight / np.maximum(weight.sum(axis=1, keepdims=True), 1.0)


def compare(surface: Surface, cutout_rgba: Image.Image, match: Match) -> list[dict[str, Any]]:
    """Paint and photo for each colour area, and the shift that is offered (None: no offer, and why)."""
    lab = to_lab(surface.colour)
    middles = split(lab)
    if not middles:
        return []
    of_area = np.linalg.norm(lab[:, None] - np.array(middles)[None], axis=2)
    area, close = of_area.argmin(axis=1), of_area.min(axis=1) < NEAR
    seen, cells = visible(surface, match, LOOKS)
    photo = _photo(cutout_rgba, LOOKS)
    h, w = photo.shape[:2]
    inner = ndimage.binary_erosion(photo[..., 3] > 250, iterations=3)  # at the edge the two do not line up
    ok = seen & close & (cells >= 0).all(axis=1) & (cells[:, 0] < w) & (cells[:, 1] < h)
    ok[ok] = inner[cells[ok, 1], cells[ok, 0]]
    photo_lab = to_lab(photo[..., :3])
    out = []
    for n, middle in enumerate(middles):
        mine = ok & (area == n)
        about: dict[str, Any] = {"share": round(float((close & (area == n)).mean()), 3), "paint": _rounded(middle),
                                 "photo": None, "shift": None, "why_not": None}  # fmt: skip
        out.append(about)
        at = np.unique(cells[mine], axis=0)
        if len(at) < 120:
            about["why_not"] = "The photo hardly shows it."
            continue
        pixels = photo_lab[at[:, 1], at[:, 0]]
        typical = np.median(pixels, axis=0)
        about["photo"] = _rounded(typical)
        spread = float(np.linalg.norm(np.percentile(pixels[:, 1:], 80, axis=0) - np.percentile(pixels[:, 1:], 20, axis=0)))
        main = _mostly(pixels)
        if spread > UNSURE or main < MOSTLY:
            about["why_not"] = "The photo shows several colours there."
            continue
        other = next((o for o in out[:-1] if o["photo"] and np.linalg.norm(np.array(o["photo"]) - typical) < NEAR
                      and np.linalg.norm(np.array(o["paint"]) - middle) > 2 * NEAR), None)  # fmt: skip
        if other:  # two parts that differ on the model cannot be one colour: a thin part beside a large one
            about["why_not"] = "It falls on another part in the photo."
            continue
        shift = typical - middle
        dimmed = typical[0] / max(middle[0], 1.0)
        if SHADE <= dimmed < 1:  # a white sofa is never quite white in a photo: shade dims light and colour alike
            shift = np.array([0.0, *(typical[1:] / dimmed - middle[1:])])
        if np.linalg.norm(middle[1:]) < NEUTRAL and np.linalg.norm(typical[1:]) < TINTED:
            shift[1:] = 0.0  # white, grey or black in a warm room: the lamp's colour, not the cloth's
        if np.linalg.norm(shift * (0.5, 1, 1)) < WORTH_IT:
            about["why_not"] = "The same already."
            continue
        limited = shift.copy()
        limited[0] = np.clip(shift[0], -MOST_LIGHT, MOST_LIGHT)
        colour = float(np.linalg.norm(shift[1:]))
        if colour > MOST_COLOUR:
            limited[1:] *= MOST_COLOUR / colour
        about["shift"] = _rounded(limited)
        about["limited"] = bool(np.abs(limited - shift).max() > 0.5)
    return out


def _mostly(lab: np.ndarray) -> float:
    """The share of the pixels that are the main colour; light and shade count half."""
    half = lab * (0.5, 1, 1)
    found = split(half)
    return float((np.linalg.norm(half - found[0], axis=1) < NEAR).mean()) if found else 0.0


def _rounded(lab: np.ndarray) -> list[float]:
    return [round(float(v), 1) for v in lab]


def offered(areas: list[dict[str, Any]]) -> bool:
    return any(a.get("shift") for a in areas)


def corrected(rgb: np.ndarray, areas: list[dict[str, Any]]) -> np.ndarray:
    """Colours (n, 3) in sRGB 0..255 with every area's shift applied. Pixels that belong to no area stay."""
    flat = np.asarray(rgb, dtype=float).reshape(-1, 3)
    middles = np.array([a["paint"] for a in areas])
    shifts = np.array([a["shift"] or [0.0, 0.0, 0.0] for a in areas])
    out = np.empty_like(flat)
    for start in range(0, len(flat), 400_000):  # a 2K texture has 4 million pixels
        lab = to_lab(flat[start : start + 400_000])
        out[start : start + 400_000] = from_lab(lab + belongs(lab, middles) @ shifts)
    return out.reshape(np.shape(rgb))


def from_lab(lab: np.ndarray) -> np.ndarray:
    fy = (lab[..., 0] + 16) / 116
    f = np.stack([fy + lab[..., 1] / 500, fy, fy - lab[..., 2] / 200], axis=-1)
    xyz = np.where(f > 6 / 29, f**3, (f - 16 / 116) / 7.787) * np.array([0.95047, 1.0, 1.08883])
    linear = np.clip(xyz @ np.array([[3.2404542, -0.9692660, 0.0556434],
                                     [-1.5371385, 1.8760108, -0.2040259],
                                     [-0.4985314, 0.0415560, 1.0572252]]), 0, 1)  # fmt: skip
    return 255 * np.where(linear <= 0.0031308, linear * 12.92, 1.055 * linear ** (1 / 2.4) - 0.055)


def repaint(gltf: dict, binary: bytes, areas: list[dict[str, Any]]) -> tuple[dict, bytes]:
    """The same model with its colour textures corrected. The model as it was generated stays in its own file."""
    gltf = mesh.copy_of(gltf)
    images = {mesh.texture_image(gltf, m.get("pbrMetallicRoughness", {}).get("baseColorTexture")) for m in gltf.get("materials", [])}
    for index in sorted(i for i in images if i is not None):
        with Image.open(io.BytesIO(mesh.image_bytes(gltf, binary, index))) as picture:
            has_alpha = "A" in picture.getbands()
            data = np.asarray(picture.convert("RGBA" if has_alpha else "RGB")).copy()
        data[..., :3] = corrected(data[..., :3], areas).round()
        binary = mesh.set_image(gltf, binary, index, Image.fromarray(data))
    return gltf, binary
