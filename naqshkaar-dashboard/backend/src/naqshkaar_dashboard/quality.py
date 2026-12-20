"""What can be measured about a generated model beyond its size: materials, loose pieces, colour, sharpness.

Pure: a trimesh scene (already fitted, metres, +Y up, front +Z) in, numbers out. Which number is too much is decided in
services/assets.py from the settings. The limits were chosen on the 15 models that are live today, next to their photos.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from naqshkaar_dashboard.cutout import to_lab

SAMPLES = 20_000

_METAL = re.compile(r"\b(metal|steel|iron|chrome|alumini?um|brass|copper|stainless)\b", re.I)
_OTHER = re.compile(
    r"\b(fabric|velvet|leather|leatherette|rexine|foam|wood|wooden|mdf|chipboard|lamin\w*|plywood|veneer|oak|walnut|"
    r"sheesham|cotton|linen|jute|rattan|cane|plastic|polypropylene|glass|marble|boucle|suede|polyester)\b", re.I)  # fmt: skip
_METAL_CATEGORIES = frozenset({"wardrobe_steel", "iron_stand"})


def is_metal_product(material: str | None, category: str | None) -> bool:
    """Metal all over, as far as the store says: only metal is named, or the category is steel furniture."""
    if category in _METAL_CATEGORIES:
        return True
    return bool(material and _METAL.search(material) and not _OTHER.search(material))


@dataclass
class Surface:
    """Points spread evenly over the model: where they are, which way they face, their colour and how metallic."""

    points: np.ndarray
    normals: np.ndarray
    colour: np.ndarray  # sRGB 0..255
    metallic: np.ndarray  # 0..1
    alpha: np.ndarray  # 0..1 as the texture has it, also where the file calls itself opaque
    texture_px: int  # shortest side of the smallest colour texture; 0 = no texture
    sharpness: float  # fine detail in the colour texture (see `_detail`)


def _to_linear(srgb: np.ndarray) -> np.ndarray:
    c = np.asarray(srgb, dtype=float) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _to_srgb(linear: np.ndarray) -> np.ndarray:
    c = np.clip(linear, 0.0, 1.0)
    return 255.0 * np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def _factor(value, default: float) -> float:
    return default if value is None else float(value)


def _lookup(image: Image.Image, uv: np.ndarray, channels: str) -> np.ndarray:
    pixels = np.asarray(image.convert(channels))
    h, w = pixels.shape[:2]
    x = np.clip((np.mod(uv[:, 0], 1.0) * w).astype(int), 0, w - 1)
    y = np.clip(((1.0 - np.mod(uv[:, 1], 1.0)) * h).astype(int), 0, h - 1)
    return pixels[y, x]


def _detail(image: Image.Image) -> float:
    """Typical step between neighbouring pixels of the texture, in L units. A blurred texture has almost none."""
    grey = np.asarray(image.convert("L"), dtype=float) * 100 / 255
    edge = np.abs(ndimage.laplace(ndimage.gaussian_filter(grey, 0.6)))
    used = grey > 1.0  # the empty space between texture islands is black
    return float(np.mean(np.clip(edge[used], 0, 20))) if used.any() else 0.0


def sample(scene, n: int = SAMPLES) -> Surface:
    """Spread `n` points over the whole scene, in proportion to area."""
    rng = np.random.default_rng(0)  # the same model always gives the same numbers
    meshes = _placed(scene)
    areas = np.array([m.area for m in meshes])
    total = areas.sum()
    parts, sizes, details = [], [], []
    for mesh, area in zip(meshes, areas, strict=True):
        count = int(round(n * area / total))
        if count == 0:
            continue
        faces = rng.choice(len(mesh.faces), count, p=mesh.area_faces / mesh.area_faces.sum())
        a, b = rng.random(count), rng.random(count)
        flip = a + b > 1
        a[flip], b[flip] = 1 - a[flip], 1 - b[flip]
        weights = np.stack([1 - a - b, a, b], axis=1)[..., None]
        points = (mesh.vertices[mesh.faces[faces]] * weights).sum(axis=1)
        colour = np.full((count, 3), 255.0)
        tint = np.ones(3)  # glTF stores baseColorFactor in linear light, textures in sRGB
        metallic, alpha = np.zeros(count), np.ones(count)
        visual = mesh.visual
        uv = getattr(visual, "uv", None)
        material = getattr(visual, "material", None)
        if material is not None:
            factor = getattr(material, "baseColorFactor", None)
            if factor is not None:
                factor = np.asarray(factor, dtype=float)
                tint = factor[:3] / (255.0 if factor.max() > 1.0 else 1.0)
            metallic[:] = _factor(getattr(material, "metallicFactor", None), 1.0)
            texture = getattr(material, "baseColorTexture", None) or getattr(material, "image", None)
            rough = getattr(material, "metallicRoughnessTexture", None)
            if uv is not None and (texture is not None or rough is not None):
                at = (np.asarray(uv)[mesh.faces[faces]] * weights).sum(axis=1)
                if texture is not None:
                    found = _lookup(texture, at, "RGBA").astype(float)
                    colour, alpha = found[:, :3], found[:, 3] / 255.0
                    sizes.append(min(texture.size))
                    details.append((area, _detail(texture)))
                if rough is not None:
                    metallic *= _lookup(rough, at, "RGB")[:, 2] / 255.0
            if not np.allclose(tint, 1.0):
                colour = _to_srgb(_to_linear(colour) * tint)
        elif getattr(visual, "kind", None) == "vertex":
            shades = np.asarray(visual.vertex_colors, dtype=float)[:, :3]
            colour = (shades[mesh.faces[faces]] * weights).sum(axis=1)
        parts.append((points, mesh.face_normals[faces], colour, metallic, alpha))
    joined = [np.concatenate([p[i] for p in parts]) for i in range(5)]
    weight = sum(a for a, _ in details)
    return Surface(*joined, min(sizes, default=0), sum(a * d for a, d in details) / weight if weight else 0.0)


def _placed(scene) -> list:
    """Every mesh of the scene with its transform applied."""
    out = []
    for name in scene.graph.nodes_geometry:
        transform, key = scene.graph[name]
        mesh = scene.geometry[key]
        if hasattr(mesh, "faces") and len(mesh.faces):
            mesh = mesh.copy()
            mesh.apply_transform(transform)
            out.append(mesh)
    return out


def metal_share(surface: Surface) -> float:
    """How much of the surface is metal (0..1)."""
    return float((surface.metallic > 0.5).mean())


def loose_pieces(scene, gap: float = 0.01) -> dict[str, float]:
    """Parts that touch nothing: the share of the surface outside the largest group of pieces, and how many.

    Pieces count as touching when their boxes are closer than `gap` metres: legs often end a hair below the seat."""
    meshes = _placed(scene)
    boxes, areas = [], []
    for mesh in meshes:
        # vertices at the same place are one vertex: texture seams split them
        _, same = np.unique(np.round(mesh.vertices, 5), axis=0, return_inverse=True)
        faces = same.reshape(-1)[mesh.faces]
        edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]]])
        size = int(faces.max()) + 1
        graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(size, size))
        _, label = connected_components(graph, directed=False)
        of_face = label[faces[:, 0]]
        order = np.argsort(of_face)
        starts = np.flatnonzero(np.r_[True, np.diff(of_face[order]) > 0])
        corner = mesh.vertices[mesh.faces[order]]
        boxes.append(np.stack([np.minimum.reduceat(corner.min(axis=1), starts),
                               np.maximum.reduceat(corner.max(axis=1), starts)], axis=1))  # fmt: skip
        areas.append(np.add.reduceat(mesh.area_faces[order], starts))
    box, area = np.concatenate(boxes), np.concatenate(areas)
    total = area.sum()
    big = np.argsort(-area)[:400]  # dust beyond the 400 largest pieces cannot matter
    box, area = box[big], area[big]
    near = np.all((box[:, None, 0] - gap <= box[None, :, 1]) & (box[None, :, 0] - gap <= box[:, None, 1]), axis=-1)
    _, group = connected_components(coo_matrix(near), directed=False)
    groups = np.bincount(group, weights=area)
    loose = np.delete(groups, groups.argmax()) / total
    return {
        "share": float(loose.sum()),
        "count": int((loose > 0.0005).sum()),
        "largest": float(loose.max()) if len(loose) else 0.0,
    }


def floor_plate(surface: Surface) -> bool:
    """A floor or rug built in under the product: the lowest 2 % covers nearly the whole footprint, while just above
    it there is far less."""
    y = surface.points[:, 1]
    height = float(np.ptp(y))
    ground = float(y.min())
    grid = 24
    lo, hi = surface.points[:, [0, 2]].min(axis=0), surface.points[:, [0, 2]].max(axis=0)

    def covered(low: float, high: float) -> float:
        band = (y >= ground + low * height) & (y <= ground + high * height)
        cells = ((surface.points[band][:, [0, 2]] - lo) / (hi - lo) * (grid - 1e-6)).astype(int)
        seen = np.zeros((grid, grid), bool)
        seen[cells[:, 0], cells[:, 1]] = True
        return float(ndimage.binary_fill_holes(seen).mean())

    return covered(0.0, 0.02) > 0.8 and covered(0.06, 0.14) < 0.45


def colour_difference(surface: Surface, cutout_rgba: Image.Image) -> float:
    """How far the model's colours are from the photo's, as a distance in Lab (2 = barely visible, 10 = clearly
    another shade, 30 = another colour). Only what a camera in front sees is compared; lightness counts half,
    because a photo has light and shade in it and the model's own colours do not."""
    rgba = np.asarray(cutout_rgba.convert("RGBA").resize((256, 256)))
    photo = to_lab(rgba[rgba[..., 3] > 200][:, :3])
    seen = (surface.normals[:, 2] > 0.1) | (surface.normals[:, 1] > 0.5)
    model = to_lab(surface.colour[seen] if seen.any() else surface.colour)
    if not len(photo) or not len(model):
        return 0.0
    # compare whole distributions, so a red sofa with brown legs is not judged by one average
    steps = np.linspace(5, 95, 19)
    gap = np.percentile(model, steps, axis=0) - np.percentile(photo, steps, axis=0)
    per_axis = np.abs(gap).mean(axis=0) * np.array([0.5, 1.0, 1.0])
    return float(np.linalg.norm(per_axis))


def photo_blackness(cutout_rgba: Image.Image) -> float:
    """Share of the product in the photo that is dark. The limit is higher than the model's (25 against 12): light
    falls on a black chair in a photo, and the model's own paint has no light in it."""
    rgba = np.asarray(cutout_rgba.convert("RGBA").resize((256, 256)))
    product = rgba[rgba[..., 3] > 200][:, :3]
    return float((to_lab(product)[:, 0] < 25).mean()) if len(product) else 0.0


def blackness(surface: Surface) -> float:
    """Share of the surface painted almost black. Such a model stays black under any light."""
    return float((to_lab(surface.colour)[:, 0] < 12).mean())
