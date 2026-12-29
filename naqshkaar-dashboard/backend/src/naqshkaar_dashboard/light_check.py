"""Has the light file the same colours as the model it was made from? Compared on the same points of the surface.

`quality.colour_difference` compares a model with a photo; this compares our own tool's output with its input, where
nothing may differ. A light file that fails is a fault of the tool, never of the model (services/assets.py).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy.spatial import cKDTree
from trimesh.triangles import closest_point, points_to_barycentric

from naqshkaar_dashboard.cutout import to_lab
from naqshkaar_dashboard.quality import _placed, _to_linear, _to_srgb

LOOK_PX = 1024  # both textures are compared at this size: the light one is half as large, so finer dots mean nothing
MEAN_LIMIT = 3.0
MOST_LIMIT = 8.0  # 95 % of the points are within this


@dataclass(frozen=True)
class Difference:
    mean: float  # CIEDE2000
    p95: float
    before: list[int]  # the mean colour of the model, sRGB
    after: list[int]  # and of the light file

    @property
    def ok(self) -> bool:
        return self.mean <= MEAN_LIMIT and self.p95 <= MOST_LIMIT

    def as_json(self) -> dict[str, object]:
        return {"mean": round(self.mean, 2), "p95": round(self.p95, 2), "before": self.before, "after": self.after}


def ciede2000(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The colour difference of two lists of Lab colours (Sharma, Wu and Dalal 2005): 1 is just visible."""
    l1, a1, b1 = a.T
    l2, a2, b2 = b.T
    mean_c = (np.hypot(a1, b1) + np.hypot(a2, b2)) / 2
    g = 0.5 * (1 - np.sqrt(mean_c**7 / (mean_c**7 + 25.0**7)))
    a1, a2 = (1 + g) * a1, (1 + g) * a2
    c1, c2 = np.hypot(a1, b1), np.hypot(a2, b2)
    h1, h2 = np.degrees(np.arctan2(b1, a1)) % 360, np.degrees(np.arctan2(b2, a2)) % 360
    grey = c1 * c2 == 0
    turn = np.where(grey, 0.0, (h2 - h1 + 180) % 360 - 180)
    # exactly opposite hues: the formula takes +180
    turn = np.where(~grey & (turn == -180) & (h2 > h1), 180.0, turn)
    dl, dc = l2 - l1, c2 - c1
    dh = 2 * np.sqrt(c1 * c2) * np.sin(np.radians(turn / 2))
    mean_l, mean_c = (l1 + l2) / 2, (c1 + c2) / 2
    far = np.abs(h1 - h2) > 180
    mean_h = np.where(grey, h1 + h2, np.where(far, (h1 + h2 + np.where(h1 + h2 < 360, 360, -360)) / 2, (h1 + h2) / 2))
    t = (1 - 0.17 * np.cos(np.radians(mean_h - 30)) + 0.24 * np.cos(np.radians(2 * mean_h))
         + 0.32 * np.cos(np.radians(3 * mean_h + 6)) - 0.20 * np.cos(np.radians(4 * mean_h - 63)))  # fmt: skip
    sl = 1 + 0.015 * (mean_l - 50) ** 2 / np.sqrt(20 + (mean_l - 50) ** 2)
    sc, sh = 1 + 0.045 * mean_c, 1 + 0.015 * mean_c * t
    swing = 30 * np.exp(-(((mean_h - 275) / 25) ** 2))
    rt = -np.sin(np.radians(2 * swing)) * 2 * np.sqrt(mean_c**7 / (mean_c**7 + 25.0**7))
    return np.sqrt((dl / sl) ** 2 + (dc / sc) ** 2 + (dh / sh) ** 2 + rt * (dc / sc) * (dh / sh))


class _Painted:
    """All triangles of a scene in place, and the colour of any point on them."""

    def __init__(self, scene) -> None:
        meshes = _placed(scene)
        self.triangles = np.concatenate([np.asarray(m.triangles) for m in meshes])
        self.normals = np.concatenate([np.asarray(m.face_normals) for m in meshes])
        self.areas = np.concatenate([np.asarray(m.area_faces) for m in meshes])
        self._owner = np.concatenate([np.full(len(m.faces), i) for i, m in enumerate(meshes)])
        self._first = np.cumsum([0, *(len(m.faces) for m in meshes)])
        self._paint = [self._of(m) for m in meshes]

    @staticmethod
    def _of(mesh) -> tuple[np.ndarray | None, np.ndarray | None, np.ndarray]:
        """(the texture's pixels, each corner's place on it, the plain colour) of one mesh."""
        visual, tint = mesh.visual, np.ones(3)
        material, uv = getattr(visual, "material", None), getattr(visual, "uv", None)
        if material is None:
            shades = np.asarray(visual.vertex_colors, dtype=float)[:, :3] if visual.kind == "vertex" else None
            return None, None if shades is None else shades[mesh.faces], np.full(3, 255.0)
        factor = getattr(material, "baseColorFactor", None)
        if factor is not None:
            factor = np.asarray(factor, dtype=float)
            tint = factor[:3] / (255.0 if factor.max() > 1.0 else 1.0)
        texture = getattr(material, "baseColorTexture", None) or getattr(material, "image", None)
        if texture is None or uv is None:
            return None, None, _to_srgb(tint)
        small = texture.convert("RGBA").convert("RGB")  # its see-through pixels keep their colour
        small.thumbnail((LOOK_PX, LOOK_PX), Image.Resampling.BOX)
        return np.asarray(small), np.asarray(uv)[mesh.faces], tint

    def spread(self, n: int, seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """`n` points over the surface, in proportion to area: (points, their triangles, their weights)."""
        rng = np.random.default_rng(seed)
        faces = rng.choice(len(self.areas), n, p=self.areas / self.areas.sum())
        a, b = rng.random(n), rng.random(n)
        flip = a + b > 1
        a[flip], b[flip] = 1 - a[flip], 1 - b[flip]
        weights = np.stack([1 - a - b, a, b], axis=1)
        return (self.triangles[faces] * weights[..., None]).sum(axis=1), faces, weights

    def colour(self, faces: np.ndarray, weights: np.ndarray) -> np.ndarray:
        out = np.empty((len(faces), 3))
        owner = self._owner[faces]
        for i, (texture, corners, tint) in enumerate(self._paint):
            mine = owner == i
            if not mine.any():
                continue
            if corners is None:
                out[mine] = tint
                continue
            at = (corners[faces[mine] - self._first[i]] * weights[mine][..., None]).sum(axis=1)
            if texture is None:
                out[mine] = at
                continue
            h, w = texture.shape[:2]
            x = np.clip((np.mod(at[:, 0], 1.0) * w).astype(int), 0, w - 1)
            y = np.clip(((1.0 - np.mod(at[:, 1], 1.0)) * h).astype(int), 0, h - 1)
            found = texture[y, x].astype(float)
            out[mine] = found if np.allclose(tint, 1.0) else _to_srgb(_to_linear(found) * tint)
        return out

    def nearest(self, points: np.ndarray, normals: np.ndarray, *, near: int = 8, dense: int = 200_000):
        """The point of this surface closest to each given one, on a side that faces the same way: (faces, weights)."""
        seeds, seed_faces, _ = self.spread(dense, seed=1)
        _, found = cKDTree(seeds).query(points, k=near)
        candidates = seed_faces[found]  # (points, near)
        flat = candidates.reshape(-1)
        wanted = np.repeat(points, near, axis=0)
        touch = closest_point(self.triangles[flat], wanted)
        gap = np.linalg.norm(touch - wanted, axis=1).reshape(candidates.shape)
        away = (self.normals[candidates] * normals[:, None]).sum(axis=-1) < 0.2
        gap = np.where(away, gap + 1e3, gap)  # only when nothing here faces the same way
        best = gap.argmin(axis=1)
        rows = np.arange(len(points))
        faces = candidates[rows, best]
        at = touch.reshape(*candidates.shape, 3)[rows, best]
        weights = np.nan_to_num(np.clip(points_to_barycentric(self.triangles[faces], at), 0, 1))
        return faces, weights / np.maximum(weights.sum(axis=1, keepdims=True), 1e-9)


def compare(original, light, n: int = 20_000) -> Difference:
    """`original` and `light`: trimesh scenes of the same model at the same place and size."""
    here, there = _Painted(light), _Painted(original)
    points, faces, weights = here.spread(n, seed=0)
    after = here.colour(faces, weights)
    before = there.colour(*there.nearest(points, here.normals[faces]))
    gap = ciede2000(to_lab(before), to_lab(after))
    return Difference(
        float(gap.mean()), float(np.percentile(gap, 95)),
        [int(round(v)) for v in before.mean(axis=0)], [int(round(v)) for v in after.mean(axis=0)],
    )  # fmt: skip
