"""Bedding on a bed's model (naqshkaar_dashboard.bedding), as a person wants it. It is part of the app's file alone: the generated
and the fitted file never change, and the app's file without it is kept beside the dressed one."""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from naqshkaar_dashboard import bedding, mesh, parts, split, webmodel
from naqshkaar_dashboard.models import Asset
from naqshkaar_dashboard.services.jobs import JobError, category_slug, now_utc, product_of
from naqshkaar_dashboard.storage import Storage

POINTS = 420_000


def is_bed(db: Session, asset: Asset) -> bool:
    product = product_of(db, asset)
    return product is not None and parts.family(category_slug(db, product["category_id"]) or "") == "bed"


def bare_path(asset: Asset) -> str:
    """The app's file as the model is."""
    return f"assets/{asset.id}.web.glb"


def dressed_path(asset: Asset) -> str:
    return f"assets/{asset.id}.dressed.glb"


# ------------------------------------------------------------------------------ the bed's shape

_Shape = tuple[np.ndarray, np.ndarray, tuple[float, float, float]]
_known: OrderedDict[str, _Shape] = OrderedDict()  # the last two beds: sliders ask for the same one again and again
_lock = threading.Lock()


def shape(data: bytes) -> _Shape:
    """Points spread evenly over the surface, which way they face, and (width, depth, height). Textures are not read."""
    gltf, binary = mesh.read_glb(data)
    bags = [b for b in split.read(gltf, binary or b"") if len(b.faces)]
    if not bags:
        raise JobError("There is no 3D shape in this file", 409)
    corners = np.concatenate([b.points[b.faces] for b in bags])
    across = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    area = np.linalg.norm(across, axis=1)
    rng = np.random.default_rng(0)
    chosen = rng.choice(len(area), POINTS, p=area / area.sum())
    a, b = rng.random(POINTS), rng.random(POINTS)
    over = a + b > 1
    a[over], b[over] = 1 - a[over], 1 - b[over]
    weight = np.stack([1 - a - b, a, b], axis=1)[..., None]
    size = corners.reshape(-1, 3).max(axis=0) - corners.reshape(-1, 3).min(axis=0)
    normals = across[chosen] / np.maximum(area[chosen, None], 1e-12)
    return (corners[chosen] * weight).sum(axis=1), normals, (float(size[0]), float(size[2]), float(size[1]))


def _shape_of(storage: Storage, asset: Asset) -> _Shape:
    if not asset.fit_path or not storage.exists(asset.fit_path):
        raise JobError("This model has not been checked yet", 409)
    key = f"{asset.id} {asset.checked_at}"
    with _lock:
        if key in _known:
            _known.move_to_end(key)
            return _known[key]
        found = shape(storage.path(asset.fit_path).read_bytes())
        _known[key] = found
        while len(_known) > 2:
            _known.popitem(last=False)
        return found


# ------------------------------------------------------------------------------ what a person wants


def _stands(asset: Asset) -> list[Any]:
    """The size and the turn the edges of the mattress belong to: after another one they are found anew."""
    size = (asset.target_width_cm, asset.target_depth_cm, asset.target_height_cm)
    return [*(str(v) for v in size), (asset.auto_yaw_deg + asset.yaw_deg) % 360]


def _mattress(wish: dict[str, Any] | None, found: _Shape) -> bedding.Mattress:
    if wish:
        try:
            return bedding.Mattress(**{k: float(wish[k]) for k in ("left", "right", "back", "front", "top")})
        except (KeyError, TypeError, ValueError) as exc:
            raise JobError("The edges of the mattress are not right") from exc
    return bedding.find(found[0], found[1], found[2][:2])


def _check(m: bedding.Mattress, size: tuple[float, float, float]) -> None:
    if not (m.left < m.right and m.back < m.front and 0.1 <= m.top <= 1.2) or max(map(abs, (m.left, m.right))) > size[0] or max(
            map(abs, (m.back, m.front))) > size[1]:  # fmt: skip
        raise JobError("The edges of the mattress are not right")


def info(db: Session, storage: Storage, asset: Asset) -> dict[str, Any]:
    """Everything the page needs to dress this bed."""
    _is_dressable(db, asset)
    found = _shape_of(storage, asset)
    now = asset.bedding if asset.bedding and asset.bedding.get("for") == _stands(asset) else None
    problem, mattress = None, None
    try:
        mattress = _mattress((now or {}).get("mattress"), found)
    except bedding.NoMattress as exc:
        problem = str(exc)
        w, d, h = found[2]
        mattress = bedding.Mattress(-w / 2 + 0.04, w / 2 - 0.04, -d / 2 + 0.08, d / 2 - 0.04, min(0.45, 0.5 * h))
    has = bedding.has_pillows(found[0], mattress)
    look = asset.bedding or {"colour": "white", "pillows": 0 if has else 2, "add_mattress": False}
    return {
        "on": asset.bedding is not None, "colour": look["colour"], "pillows": look["pillows"], "add_mattress": look["add_mattress"],
        "mattress": bedding.as_json(mattress), "by_hand": bool((now or {}).get("mattress")), "problem": problem, "has_pillows": has,
        "colours": bedding.COLOURS, "size_m": {"width": found[2][0], "depth": found[2][1], "height": found[2][2]},
        "bare_url": f"/api/assets/{asset.id}/web-file?bare=true&v={(asset.metrics or {}).get('bare_sha256', '')[:12]}",
    }  # fmt: skip


def _is_dressable(db: Session, asset: Asset) -> None:
    if not is_bed(db, asset):
        raise JobError("Only a bed can be dressed", 409)
    if asset.status in ("received", "checking"):
        raise JobError("This model is being checked; wait a moment", 409)


def look_of(colour: str, pillows: int, add_mattress: bool) -> bedding.Look:
    if pillows not in (0, 2, 4):
        raise JobError("No pillows, two or four")
    try:
        return bedding.Look(bedding.hex_colour(colour), pillows, add_mattress)
    except ValueError as exc:
        raise JobError(str(exc)) from exc


def make(found: _Shape, look: bedding.Look, wish: dict[str, Any] | None) -> tuple[bytes, bedding.Mattress]:
    m = _mattress(wish, found)
    _check(m, found[2])
    try:
        return bedding.write(bedding.dress(found[0], found[2], m, look)), m
    except bedding.NoMattress:
        raise
    except ValueError as exc:
        raise JobError(str(exc)) from exc


def preview(db: Session, storage: Storage, asset: Asset, look: bedding.Look, wish: dict[str, Any] | None) -> bytes:
    """The bedding alone, for the page to lay over the model at once."""
    _is_dressable(db, asset)
    try:
        return make(_shape_of(storage, asset), look, wish)[0]
    except bedding.NoMattress as exc:
        raise JobError(str(exc), 409) from exc


def save(db: Session, storage: Storage, asset: Asset, look: bedding.Look | None, wish: dict[str, Any] | None, by: str) -> None:
    """Dress it, or (None) take the bedding away. The app's file changes at once; nothing is generated or checked anew."""
    from naqshkaar_dashboard.services import assets

    _is_dressable(db, asset)
    if not assets.light_is_current(asset) or not storage.exists(bare_path(asset)):
        raise JobError("It has no current file for the app: press “Make the app version again” first", 409)
    if look is None:
        asset.bedding = None
        use_bare(storage, asset)
        return
    if asset.distortion and assets.shown_as_a_box(asset):
        raise JobError("The app shows this bed as a box: bedding would not be seen. Correct the size first", 409)
    if wish:
        _check(_mattress(wish, _shape_of(storage, asset)), _shape_of(storage, asset)[2])
    before = asset.bedding
    asset.bedding = {"colour": look.colour, "pillows": look.pillows, "add_mattress": look.add_mattress, "mattress": wish,
                     "for": _stands(asset), "by": by, "at": now_utc().isoformat()}  # fmt: skip
    problem = put_on(storage, asset, _shape_of(storage, asset))
    if problem:
        asset.bedding = before
        raise JobError(problem, 409)


# ------------------------------------------------------------------------------ the app's file


def use_bare(storage: Storage, asset: Asset) -> None:
    data = storage.path(bare_path(asset)).read_bytes()
    _points_to(asset, bare_path(asset), data, (asset.metrics or {}).get("bare_triangles") or asset.web_triangles)
    storage.path(dressed_path(asset)).unlink(missing_ok=True)


def _points_to(asset: Asset, path: str, data: bytes, triangles: int | None) -> None:
    asset.web_path, asset.web_size_bytes, asset.web_triangles = path, len(data), triangles
    asset.metrics = {**asset.metrics, "web_sha256": hashlib.sha256(data).hexdigest(), "web_made_at": now_utc().isoformat()}


def put_on(storage: Storage, asset: Asset, found: _Shape | None = None) -> str | None:
    """Make the dressed file from the bare one and use it. Returns why not, in words; the bare file is used then."""
    wish = asset.bedding or {}
    bare = storage.path(bare_path(asset)).read_bytes()
    try:
        sizes_match = wish.get("for") == _stands(asset)
        look = bedding.Look(wish["colour"], wish["pillows"], wish["add_mattress"])
        extra, _ = make(found or shape(storage.path(asset.fit_path).read_bytes()), look, wish.get("mattress") if sizes_match else None)
        dressed, info_ = webmodel.dress(bare, extra)
    except (bedding.NoMattress, JobError, webmodel.WebModelError, KeyError) as exc:
        return f"The bed could not be dressed: {exc}"
    wanted = asset.fitted_extents_m or {}
    size = np.subtract(info_["max"], info_["min"])
    if any(size[n] > wanted[k] + mesh.tolerance_m(wanted[k]) for n, k in enumerate(("width", "height", "depth")) if k in wanted):
        return "The bed could not be dressed: the bedding would stand out of the listed size."
    storage.write(dressed_path(asset), dressed)
    _points_to(asset, dressed_path(asset), dressed, int(info_["triangles"]))
    return None


__all__ = ["info", "is_bed", "look_of", "make", "preview", "put_on", "save", "shape", "use_bare"]
