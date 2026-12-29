"""Judging a store's picture for 3D use, and turning it into a cut-out of only the product.

Pure functions on pictures, plus the background remover. No database, no store.

What makes a good picture for image-to-3D: one product, whole, on a plain background, seen slightly from the side, at a
high resolution. `judge` scores each of these between 0 and 1; the view angle is only a hint (the shape of the product's
base), so it weighs least. A drawing with measurements is worth nothing.

The remover is BiRefNet (lite), MIT licence, weights included (the authors' own statement, quoted in
docs/CUTOUT_MODEL.md). It runs on the CPU in a process of its own: it needs several GB while it works, and all of it is
given back when the process ends.
"""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from scipy import ndimage

LOOK_PX = 512  # pictures are judged at this size
MAX_CUTOUT_PX = 2048
MARGIN = 0.05  # empty space left around the product in a cut-out

# No holes through the body: an enclosed hole in the mask is glass, a mirror or a pale panel, not air.
SOLID = frozenset({
    "bed", "bed_single", "bed_double", "bed_king", "bed_bunk", "mattress", "nightstand", "dresser", "wardrobe",
    "wardrobe_wooden", "wardrobe_steel", "chest", "sofa", "sofa_set_l_corner", "sofa_cum_bed", "tv_unit",
    "display_cabinet", "sideboard", "crockery_cabinet", "storage", "shoe_rack", "mirror", "rug", "wall_art",
})  # fmt: skip
# Several separate pieces belong to the product.
SETS = frozenset({"bed_set", "sofa_set_3_1_1", "sofa_set_3_2_1", "dining_set", "floor_seating"})


class PictureError(Exception):
    """The file is not a picture that can be used."""


def open_picture(data: bytes) -> Image.Image:
    """Upright, RGB or RGBA (only when some of it really is transparent)."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                return rgba if rgba.getchannel("A").getextrema()[0] < 250 else rgba.convert("RGB")
            return img.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise PictureError(f"not a usable picture: {exc}") from exc


def says_ai(data: bytes) -> bool:
    """The file's own provenance note (C2PA / IPTC) says that a trained model made the picture."""
    return b"trainedAlgorithmicMedia" in data or b"TrainedAlgorithmicMedia" in data


def to_lab(rgb: np.ndarray) -> np.ndarray:
    """sRGB 0..255 (..., 3) -> CIE Lab (D65). Distances in Lab are close to how different colours look."""
    c = np.asarray(rgb, dtype=np.float64) / 255.0
    linear = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = linear @ np.array([[0.4124564, 0.2126729, 0.0193339],
                             [0.3575761, 0.7151522, 0.1191920],
                             [0.1804375, 0.0721750, 0.9503041]]) / np.array([0.95047, 1.0, 1.08883])  # fmt: skip
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], axis=-1)


# ------------------------------------------------------------------------------ judging


def _small(img: Image.Image, mask: Image.Image | None) -> tuple[np.ndarray, np.ndarray | None]:
    scale = LOOK_PX / max(img.size)
    size = (max(8, round(img.width * scale)), max(8, round(img.height * scale)))
    if img.mode == "RGBA":  # what is under the transparent part is not to be seen: show it on white
        mask = mask if mask is not None else img.getchannel("A")
        img = Image.alpha_composite(Image.new("RGBA", img.size, "white"), img)
    rgb = np.asarray(img.convert("RGB").resize(size, Image.Resampling.BILINEAR))
    small = None if mask is None else np.asarray(mask.resize(size, Image.Resampling.BILINEAR)) > 127
    return rgb, small


def _background(lab: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    """(how much of the picture's edge is one plain colour, what is not that background, what has its colour)."""
    h, w = lab.shape[:2]
    frame = max(2, round(0.03 * min(h, w)))
    edge = np.ones((h, w), bool)
    edge[frame:-frame, frame:-frame] = False
    colour = np.median(lab[edge], axis=0)
    like = np.linalg.norm(lab - colour, axis=-1) < 8.0
    plain = float(like[edge].mean())
    labels, _ = ndimage.label(like)
    outside = np.unique(labels[edge & like])
    return plain, ~np.isin(labels, outside[outside > 0]), like


def _ramp(value: float, low: float, high: float) -> float:
    return float(np.clip((value - low) / (high - low), 0.0, 1.0))


def pieces(mask: np.ndarray) -> list[float]:
    """Areas of the separate things in a mask, largest first, as shares of the largest. Dust is left out."""
    labels, n = ndimage.label(mask)
    if n == 0:
        return []
    areas = np.sort(np.bincount(labels.ravel())[1:])[::-1].astype(float)
    return [float(share) for share in areas / areas[0] if share >= 0.01]


def _edges_touched(mask: np.ndarray) -> int:
    edges = (mask[0], mask[-1], mask[:, 0], mask[:, -1])
    return sum(bool(e.mean() > 0.02) for e in edges)


def three_quarter_hint(mask: np.ndarray) -> float:
    """0 = seen straight from the front, towards 1 = seen from a corner. From the front, the product's base is one
    straight level line; from a corner it runs to a point, so its outer ends are higher than its lowest part."""
    columns = np.flatnonzero(mask.any(axis=0))
    if len(columns) < 20:
        return 0.0
    height = int(np.ptp(np.flatnonzero(mask.any(axis=1)))) + 1
    bottom = np.array([np.flatnonzero(mask[:, c])[-1] for c in columns], dtype=float)
    edge = max(3, len(columns) // 10)
    ends = (np.percentile(bottom[:edge], 90), np.percentile(bottom[-edge:], 90))
    lift = (bottom.max() - min(ends)) / height
    return _ramp(lift, 0.02, 0.15)


def has_measurements(thing: np.ndarray) -> bool:
    """Arrows with sizes drawn around the product: long strokes of a pen's width that do not belong to it."""
    labels, n = ndimage.label(thing, np.ones((3, 3)))
    if n < 2:
        return False
    product = np.bincount(labels.ravel())[1:].argmax() + 1
    solid = ndimage.binary_erosion(thing, iterations=3)
    for i, (rows, columns) in enumerate(ndimage.find_objects(labels), 1):
        length = max((rows.stop - rows.start) / thing.shape[0], (columns.stop - columns.start) / thing.shape[1])
        if i != product and length >= 0.2 and not (solid[rows, columns] & (labels[rows, columns] == i)).any():
            return True
    return False


WEIGHTS = {"resolution": 0.2, "plain": 0.25, "single": 0.2, "whole": 0.2, "size": 0.1, "angle": 0.05}


def judge(img: Image.Image, mask: Image.Image | None = None, *, is_set: bool = False) -> dict[str, float]:
    """Scores 0..1 and their weighted `total` (0..100). With a `mask` (the cut-out), what is in the picture is
    measured on it; without one only a plain background shows where the product is."""
    rgb, small = _small(img, mask)
    lab = to_lab(rgb)
    plain, guess, like = _background(lab)
    thing = small if small is not None else (guess if plain >= 0.85 else None)
    scores = {
        "resolution": _ramp(min(img.size), 400, 1200),
        "plain": _ramp(plain, 0.5, 0.97),
        # unknown until there is a cut-out: neither good nor bad
        "single": 0.5, "whole": 0.5, "size": 0.5, "angle": 0.5, "drawing": 0.0,
        "measured": float(plain >= 0.85 and has_measurements(guess)),
    }  # fmt: skip
    if thing is not None:
        if not thing.any():
            return {**{k: 0.0 for k in scores}, "total": 0.0}
        others = pieces(thing)[1:]
        scores["single"] = 1.0 if is_set else 1.0 - _ramp(sum(others), 0.02, 0.5)
        scores["whole"] = {0: 1.0, 1: 0.4}.get(_edges_touched(thing), 0.0)
        scores["size"] = min(_ramp(thing.mean(), 0.05, 0.25), 1.0 - _ramp(thing.mean(), 0.85, 1.0))
        scores["angle"] = three_quarter_hint(thing)
        # Lines and figures on white: almost no ink is left once thin strokes are rubbed out.
        ink = guess & ~like
        kept = ndimage.binary_erosion(ink, iterations=3).sum() / max(1, ink.sum())
        grey = float(np.hypot(lab[..., 1], lab[..., 2])[ink].mean()) if ink.any() else 0.0
        if plain >= 0.85 and kept < 0.3 and grey < 12:
            scores["drawing"] = 1.0
    total = 100 * sum(WEIGHTS[k] * scores[k] for k in WEIGHTS) * (1.0 - scores["drawing"])
    return {k: round(v, 3) for k, v in scores.items()} | {"total": round(total, 1)}


# ------------------------------------------------------------------------------ masks and cut-outs


def clean_mask(mask: Image.Image, category: str | None, *, is_set: bool = False) -> tuple[Image.Image, list[dict]]:
    """Keep the product only: separate things beside it go (a lamp, a plant, a side table), and enclosed holes in a
    solid product are filled (mirrors and glass doors look like background to the remover).

    Returns the mask and notes; a note with `look: true` means a person should check before GPU time is spent."""
    alpha = np.asarray(mask.convert("L")).copy()
    scale = LOOK_PX / max(mask.size)
    size = (max(8, round(mask.width * scale)), max(8, round(mask.height * scale)))
    small = np.asarray(mask.convert("L").resize(size, Image.Resampling.BILINEAR)) > 127
    notes: list[dict] = []
    labels, n = ndimage.label(small)
    if n == 0:
        return mask, [{"code": "nothing_found", "look": True}]
    areas = np.bincount(labels.ravel())
    areas[0] = 0
    main = int(areas.argmax())
    share = areas / areas[main]
    set_like = is_set or (category in SETS)
    keep = share >= (0.1 if set_like else 1.0)
    dropped = [float(s) for i, s in enumerate(share) if i and not keep[i] and s >= 0.01]
    if dropped:
        # something nearly as big as the product: which of the two is the product?
        notes.append({"code": "other_things_removed", "count": len(dropped), "share": round(max(dropped), 3),
                      "look": max(dropped) >= 0.5})  # fmt: skip
    kept = keep[labels] & (labels > 0)
    if (category in SOLID) and not set_like:
        filled = ndimage.binary_fill_holes(kept)
        share_filled = float((filled & ~kept).sum() / max(1, filled.sum()))
        if share_filled > 0.002:
            notes.append({"code": "holes_filled", "share": round(share_filled, 3), "look": share_filled > 0.03})
    else:
        filled = kept
    full = (mask.width, mask.height)
    # one pixel wider than measured at the small size, so soft edges survive
    near = np.asarray(Image.fromarray(ndimage.binary_dilation(kept, iterations=2)).resize(full)) > 0
    holes = np.asarray(Image.fromarray(filled & ~ndimage.binary_dilation(~filled, iterations=1)).resize(full)) > 0
    alpha[~near] = 0
    if (category in SOLID) and not set_like:
        alpha[holes] = 255
    edges = _edges_touched(filled)
    if edges:
        notes.append({"code": "touches_the_edge", "edges": edges, "look": True})
    covered = float(filled.mean())
    if covered < 0.05:
        notes.append({"code": "very_small", "share": round(covered, 3), "look": True})
    return Image.fromarray(alpha), notes


def compose(original: Image.Image, mask: Image.Image) -> bytes:
    """The product alone, cropped with a margin, as an RGBA PNG. The colours are the store's, never changed."""
    if mask.size != original.size:
        mask = mask.resize(original.size, Image.Resampling.BILINEAR)
    box = mask.point(lambda a: 255 if a > 8 else 0).getbbox()
    if box is None:
        raise PictureError("the mask is empty: nothing is left of the product")
    rgba = original.convert("RGB").copy()
    rgba.putalpha(mask)
    margin = round(MARGIN * max(box[2] - box[0], box[3] - box[1]))
    size = (box[2] - box[0] + 2 * margin, box[3] - box[1] + 2 * margin)
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    out.paste(rgba.crop(box), (margin, margin))
    out.thumbnail((MAX_CUTOUT_PX, MAX_CUTOUT_PX), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    out.save(buffer, format="PNG")
    return buffer.getvalue()


def png(img: Image.Image) -> bytes:
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


# ------------------------------------------------------------------------------ the remover


class Remover(Protocol):
    name: str
    licence: str

    def masks(self, pictures: list[Path]) -> list[Image.Image]:
        """One mask ("L", the picture's size) per picture."""
        ...


MODEL_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx"
MODEL_SHA256 = "5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333"


class CutoutModelMissing(Exception):
    pass


class OutOfMemory(RuntimeError):
    """The remover's process ran out of memory: not the picture's fault, so it is tried again when there is some."""


@dataclass
class BiRefNet:
    """Runs `python -m naqshkaar_dashboard.birefnet` so the memory is free again afterwards."""

    model: Path
    name: str = "BiRefNet-lite (swin_v1_tiny, epoch 232)"
    licence: str = "MIT (code and weights, see docs/CUTOUT_MODEL.md)"
    timeout_per_picture: int = 600
    batch: int = 8

    def masks(self, pictures: list[Path]) -> list[Image.Image]:
        if not self.model.is_file():
            raise CutoutModelMissing(
                f"The cut-out model is missing ({self.model}). Run: naqshkaar-dashboard get-cutout-model"
            )
        out: list[Image.Image] = []
        for start in range(0, len(pictures), self.batch):
            out += self._run(pictures[start : start + self.batch])
        return out

    def _run(self, pictures: list[Path]) -> list[Image.Image]:
        import tempfile

        with tempfile.TemporaryDirectory(prefix="cutout-") as folder:
            targets = [Path(folder) / f"{i}.png" for i in range(len(pictures))]
            for _ in range(2):  # when memory ran out, a new process carries on with what is missing
                todo = [(p, t) for p, t in zip(pictures, targets, strict=True) if not t.is_file()]
                if not todo:
                    break
                done = subprocess.run(  # noqa: S603 - our own module, no shell
                    [sys.executable, "-m", "naqshkaar_dashboard.birefnet", str(self.model),
                     *(str(p) for pair in todo for p in pair)],
                    capture_output=True, text=True, timeout=self.timeout_per_picture * len(todo),
                )  # fmt: skip
            if not all(t.is_file() for t in targets):
                if "bad allocation" in done.stderr or "Failed to allocate" in done.stderr:
                    raise OutOfMemory("the background remover ran out of memory (it needs about 5 GB): close other programs and run it again")
                raise RuntimeError(f"the background remover stopped: {(done.stderr or done.stdout)[-600:]}")
            masks = []
            for target in targets:
                with Image.open(target) as mask:
                    masks.append(mask.convert("L").copy())
            return masks


def download_model(target: Path, client) -> None:
    """Fetch the weights once and check them: a file with another checksum is never used."""
    digest = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    with client.stream("GET", MODEL_URL, follow_redirects=True) as response:
        response.raise_for_status()
        with partial.open("wb") as fh:
            for chunk in response.iter_bytes(1 << 20):
                digest.update(chunk)
                fh.write(chunk)
    if digest.hexdigest() != MODEL_SHA256:
        partial.unlink()
        raise RuntimeError("the downloaded cut-out model has the wrong checksum; nothing was kept")
    partial.replace(target)
