"""Checking generated models, fitting them to the product's real size, and a person's review.

    received --check--> in_review --approve--> approved
                  \\--> needs_correction        \\--reject--> rejected
    any checked model --turn / check again--> received (checked again)
    approved, but the product's size changed since --> stale (check again)

A failed REQUIRED check means needs_correction: such a model can never be approved.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
from datetime import timedelta
from decimal import Decimal
from typing import Any

import numpy as np
from PIL import Image
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from naqshkaar_dashboard import (
    cutout,
    flat,
    materials,
    mesh,
    paint,
    photo_match,
    quality,
    scraper,
    webmodel,
)
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import session_scope
from naqshkaar_dashboard.models import Asset, GenerationJob, ProductPicture
from naqshkaar_dashboard.services.jobs import JobError, category_slug, get_product, now_utc, settle
from naqshkaar_dashboard.storage import Storage

CHECK_LABELS = {
    "file_readable": "File opens",
    "geometry_finite": "Coordinates are valid",
    "geometry_non_degenerate": "Has a real 3D shape",
    "embedded_resources": "Self-contained (textures inside the file)",
    "dimensions_available": "Product has a complete size",
    "dimension_source": "Size comes from the store",
    "scale_distortion": "Proportions match the product",
    "extent_width": "Width matches",
    "extent_depth": "Depth matches",
    "extent_height": "Height matches",
    "file_reloads": "Fitted file opens again",
    "metallic": "Only metal looks like metal",
    "loose_pieces": "Nothing floats or was left over",
    "floor_plate": "No floor built in",
    "photo_match": "Looks like the photo from its angle",
    "colour_match": "Colours match the photo",
    "glass": "Glass is see-through",
    "texture": "Texture is sharp",
    "web_file": "Light file for the app",
    "web_detail": "Fabric and grain kept in the light file",
    "triangle_budget": "Light enough for a browser",
    "file_size": "File size",
    "visual_review": "Checked by a person",
}
REQUIRED = {
    "file_readable", "geometry_finite", "geometry_non_degenerate", "embedded_resources",
    "dimensions_available", "scale_distortion", "extent_width", "extent_depth", "extent_height",
    "file_reloads", "loose_pieces", "colour_match", "web_file", "file_size",
}  # fmt: skip
REVIEWABLE = ("in_review",)
REJECT_REASONS = {
    "another_product": "It is not this product",
    "extra_things": "Something extra was built in",
    "parts_missing": "Parts are missing or broken",
    "shape_wrong": "The shape is wrong",
    "colour_wrong": "The colours are wrong",
    "texture_poor": "The surface is blurred or smeared",
    "size_wrong": "The listed size is wrong",
    "other": "Something else",
}


class Checks:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(self, code: str, outcome: str, message: str = "", measured: Any = None) -> None:
        self.items.append({
            "code": code, "label": CHECK_LABELS.get(code, code), "outcome": outcome,
            "message": message, "measured": measured, "required": code in REQUIRED,
        })  # fmt: skip

    def failed(self) -> list[str]:
        return [c["code"] for c in self.items if c["outcome"] == "fail" and c["required"]]


def _target_m(product: Any) -> tuple[float, float, float] | None:
    values = [product["width_cm"], product["depth_cm"], product["height_cm"]]
    if any(v is None or v <= 0 for v in values):
        return None
    w, d, h = (float(v) / 100 for v in values)
    return w, d, h


def _load_scene(data: bytes):
    import trimesh

    scene = trimesh.load(io.BytesIO(data), file_type="glb", force="scene")
    geometry = [g for g in scene.geometry.values() if hasattr(g, "vertices")]
    if not geometry:
        raise ValueError("the file contains no mesh")
    return scene, geometry


def _matches(measured: float, expected: float) -> bool:
    return abs(measured - expected) <= mesh.tolerance_m(expected) + 1e-9


def _light_file(asset: Asset, storage: Storage, fitted: bytes, matrix: np.ndarray, remove_metal: bool,
                target: tuple[float, float, float] | None, changed: bool) -> tuple[bytes, dict[str, Any], str]:  # fmt: skip
    """The file for the app. A light file the worker sent is used when it really is the same model: not when its paint,
    metal or glass was put right here (`changed`)."""
    if not changed and asset.worker_web_path and storage.exists(asset.worker_web_path):
        try:
            gltf, binary = mesh.read_glb(storage.path(asset.worker_web_path).read_bytes())
            if remove_metal:
                gltf = mesh.without_metal(gltf)
            data, info = webmodel.build(mesh.write_glb(mesh.wrap_scene(gltf, matrix), binary))
            size = np.subtract(info["max"], info["min"])
            wanted = (target[0], target[2], target[1]) if target else None
            if wanted is None or all(_matches(m, w) for m, w in zip(size, wanted, strict=True)):
                return data, info, "worker"
        except (ValueError, webmodel.WebModelError):
            pass  # not usable: make one from the master instead
    data, info = webmodel.build(fitted)
    return data, info, "dashboard"


def _check_looks(checks: Checks, db: Session, storage: Storage, asset: Asset, product: Any, scene: Any,
                 surface: quality.Surface) -> None:  # fmt: skip
    """Loose pieces, a built-in floor, colour and sharpness: measured here; a person has the last word."""
    s = get_settings()
    category = category_slug(db, product["category_id"])
    several = category in cutout.SETS or len(product["components"] or []) > 1
    loose = quality.loose_pieces(scene)
    asset.metrics = {**asset.metrics, "loose": loose}
    if several:
        checks.add("loose_pieces", "pass", "A set: several separate pieces belong to it.", loose)
    elif loose["share"] > s.loose_warn:
        checks.add("loose_pieces", "fail" if loose["share"] > s.loose_fail else "warn",
                   f"{loose['count']} piece(s) touch nothing ({loose['share']:.1%} of the surface): something from "
                   "the photo's surroundings, or a part came loose.", loose)  # fmt: skip
    else:
        checks.add("loose_pieces", "pass", "Everything is connected.", loose)
    if category not in flat.FLAT and quality.floor_plate(surface):
        checks.add("floor_plate", "warn", "There seems to be a floor or rug built in under the product.")

    picture = db.get(ProductPicture, asset.picture_id) if asset.picture_id else None
    if picture is not None and picture.cutout_path and storage.exists(picture.cutout_path):
        with Image.open(storage.path(picture.cutout_path)) as photo:
            difference = quality.colour_difference(surface, photo)
            photo_black = quality.photo_blackness(photo)
        black = quality.blackness(surface)
        asset.metrics = {**asset.metrics, "colour_difference": round(difference, 1), "black": round(black, 2)}
        if black - photo_black > s.black_fail:
            checks.add("colour_match", "fail",
                       f"{black:.0%} of the model is painted black, but only {photo_black:.0%} of the product in "
                       "the photo is dark.", difference)  # fmt: skip
        elif difference > s.colour_fail:
            checks.add("colour_match", "fail", f"Its colours are far from the photo's (distance {difference:.0f}).", difference)
        elif difference > s.colour_warn:
            checks.add("colour_match", "warn", f"Compare the colours with the photo (distance {difference:.0f}).", difference)
        else:
            checks.add("colour_match", "pass", f"Distance {difference:.0f}.", difference)
    asset.metrics = {**asset.metrics, "sharpness": round(surface.sharpness, 2), "texture_px": surface.texture_px}
    if surface.texture_px == 0:
        checks.add("texture", "warn", "The model has no texture.")
    elif surface.texture_px < 1024:
        checks.add("texture", "warn", f"The texture is small ({surface.texture_px} px): it will look soft up close.")
    elif surface.sharpness < s.sharpness_warn:
        checks.add("texture", "warn", f"The texture has almost no detail ({surface.sharpness:.2f}): blurred, or a plain surface?")
    else:
        checks.add("texture", "pass", f"{surface.texture_px} px, detail {surface.sharpness:.1f}")


def _photo_comparison(checks: Checks, db: Session, storage: Storage, asset: Asset, category: str | None, scene: Any) -> None:
    """The model beside its photo, from the photo's angle: how well the outlines cover each other, and what the paint of
    each colour area is in the photo. Both only inform; a person decides."""
    s = get_settings()
    asset.photo_match = None
    picture = db.get(ProductPicture, asset.picture_id) if asset.picture_id else None
    if picture is None or not picture.cutout_path or not storage.exists(picture.cutout_path) or category in flat.FLAT:
        return  # a rug or a picture is made from the photo itself
    with Image.open(storage.path(picture.cutout_path)) as opened:
        photo = opened.convert("RGBA")
    surface = quality.sample(scene, 60_000)
    try:
        match = photo_match.find(surface, photo)
    except ValueError:  # an empty cut-out
        return
    good = match.overlap >= s.paint_match_min and match.elsewhere is None
    areas = asset.paint["areas"] if asset.paint else paint.compare(surface, photo, match) if good else []
    offered = not asset.paint and paint.offered(areas)
    if offered:  # only what brings the whole model closer to the photo
        after = dataclasses.replace(surface, colour=paint.corrected(surface.colour, areas))
        offered = quality.colour_difference(after, photo) < quality.colour_difference(surface, photo)
    found = {**match.as_json(), "areas": areas, "offered": offered, "pictures": 2}

    side = 480
    dense = quality.sample(scene, 400_000)
    tiles = [photo_match.photo(photo, side), photo_match.draw(dense, match, side)]
    if asset.paint or found["offered"]:
        tiles.append(photo_match.draw(dense, match, side, paint.corrected(dense.colour, areas)))
        found["pictures"] = 3
    buffer = io.BytesIO()
    photo_match.beside(tiles, side).save(buffer, "WEBP", quality=90)
    storage.write(photo_picture(asset), buffer.getvalue())
    asset.photo_match = found

    asset.metrics = {**asset.metrics, "photo_overlap": found["overlap"]}
    if match.overlap < s.photo_match_warn:
        checks.add("photo_match", "warn",
                   f"Its outline covers only {match.overlap:.0%} of the photo's: compare them side by side. Something else may "
                   "be in the cut-out, or the shape is wrong.", match.overlap)  # fmt: skip
    elif match.elsewhere is not None:
        checks.add("photo_match", "warn",
                   f"{match.overlap:.0%}, but another side of it fits the photo better: is its front at the front label?",
                   match.overlap)  # fmt: skip
    else:
        checks.add("photo_match", "pass", f"The outlines cover each other by {match.overlap:.0%}.", match.overlap)


def photo_picture(asset: Asset) -> str:
    """The photo, the model from its angle and (with a correction) the model corrected, next to each other."""
    return f"assets/{asset.id}.photo.webp"


def _score(asset: Asset) -> float:
    """One number to put the better candidate first. It decides nothing else."""
    m = asset.metrics
    score = 100.0
    if asset.distortion:
        score -= min(40.0, (asset.distortion - 1.0) * 250)
    score -= min(30.0, m.get("colour_difference") or 0.0)
    if m.get("photo_overlap") is not None:  # 0.95 is as good as it gets: a photo is never a perfect outline
        score -= min(30.0, 80 * max(0.0, 0.95 - m["photo_overlap"]))
    score -= min(20.0, 200 * (m.get("loose") or {}).get("share", 0.0))
    score -= 5.0 if (m.get("texture_px") or 0) < 1024 else 0.0
    return round(max(0.0, score), 1)


def check_asset(db: Session, storage: Storage, asset: Asset) -> None:
    """Check one model, write the fitted file and the light file for the app. Uses the product's CURRENT size."""
    settings = get_settings()
    product = get_product(db, asset.product_id)
    checks = Checks()
    asset.check_error = None
    asset.metrics = {}
    asset.stretch_confirmed_by = asset.front_confirmed_by = None

    def finish(status: str, error: str | None = None) -> None:
        checks.add("visual_review", "pending", "Waiting for a person: approve or reject.")
        asset.checks = checks.items
        asset.status = status
        asset.check_error = error
        asset.checked_at = now_utc()
        asset.metrics = {**asset.metrics, "score": _score(asset) if status == "in_review" else 0.0}
        if asset.job_id:
            job = db.get(GenerationJob, asset.job_id)
            if job is not None:
                db.flush()
                settle(db, job)

    if product is None:
        checks.add("dimensions_available", "fail", "The product no longer exists.")
        return finish("needs_correction", "product missing")
    asset.target_width_cm = product["width_cm"]
    asset.target_depth_cm = product["depth_cm"]
    asset.target_height_cm = product["height_cm"]

    data = storage.path(asset.glb_path).read_bytes()
    try:
        gltf, binary = mesh.read_glb(data)
        if mesh.is_packed(gltf):
            data = webmodel.decode(data)
            gltf, binary = mesh.read_glb(data)
        scene, geometry = _load_scene(data)
    except Exception as exc:  # noqa: BLE001 - any reader error is the file's problem
        checks.add("file_readable", "fail", f"Could not read the GLB: {exc}")
        return finish("needs_correction", str(exc))
    checks.add("file_readable", "pass", f"{len(geometry)} mesh part(s)")

    if not all(np.isfinite(np.asarray(g.vertices)).all() for g in geometry):
        checks.add("geometry_finite", "fail", "The model has invalid (infinite or NaN) coordinates.")
        return finish("needs_correction", "non-finite geometry")
    checks.add("geometry_finite", "pass")

    lo, hi = (np.asarray(b, dtype=float) for b in scene.bounds)
    extent = hi - lo
    native = {"x": float(extent[0]), "y": float(extent[1]), "z": float(extent[2])}
    if (extent <= 1e-6).any():
        checks.add("geometry_non_degenerate", "fail", "The model is flat on at least one axis.", native)
        return finish("needs_correction", "degenerate geometry")
    checks.add("geometry_non_degenerate", "pass", measured=native)

    external = mesh.external_resources(gltf)
    checks.add(
        "embedded_resources",
        "fail" if external else "pass",
        "; ".join(external) if external else "Everything is inside the file.",
    )

    asset.triangles = sum(len(getattr(g, "faces", [])) for g in geometry)
    target = _target_m(product)
    if target is None:
        checks.add("dimensions_available", "fail", "Set the product's width, depth and height first.")
        matrix = mesh.floor_and_centre(lo, hi, asset.yaw_deg)
        asset.auto_yaw_deg, asset.scale_factors, asset.distortion = 0, None, None
    else:
        width, depth, height = target
        checks.add("dimensions_available", "pass", f"{width:.3f} × {depth:.3f} × {height:.3f} m")
        if product["dimension_source"] == "category_default":
            checks.add("dimension_source", "warn",
                       "The size is a typical size for the category, not the product's own: it cannot be "
                       "published until real dimensions are set.")  # fmt: skip
        else:
            checks.add("dimension_source", "pass", product["dimension_source"] or "")
        auto = mesh.best_quarter_turn(lo, hi, width=width, depth=depth, height=height)
        plan = mesh.plan_fit(lo, hi, width=width, depth=depth, height=height,
                             yaw_deg=(auto + asset.yaw_deg) % 360)  # fmt: skip
        matrix = plan.matrix
        asset.auto_yaw_deg = auto
        asset.scale_factors = plan.factors
        asset.distortion = plan.distortion
        asset.metrics = {**asset.metrics, "correction": plan.correction}
        # rounded, so exactly 1.08 is not refused for its fifteenth decimal
        stretch = round(plan.distortion, 6)
        if stretch > settings.distortion_fail:
            checks.add("scale_distortion", "fail",
                       f"Fitting it to the product stretches one side ×{stretch:.2f} more than another: "
                       "the shape does not match. Another candidate or picture is needed, or the listed size is wrong.",
                       plan.factors)  # fmt: skip
        elif stretch > settings.distortion_warn:
            checks.add("scale_distortion", "warn",
                       f"Proportions stretched ×{stretch:.2f} to fit: compare both shapes side by side.", plan.factors)
        else:
            checks.add("scale_distortion", "pass", f"×{stretch:.2f}", plan.factors)

    surface = quality.sample(scene)
    category = category_slug(db, product["category_id"])
    metal = quality.metal_share(surface)
    asset.metrics = {**asset.metrics, "metal_share": round(metal, 3)}
    remove_metal = metal > settings.metal_share_fix and not quality.is_metal_product(product["material"], category)
    metal_parts = materials.metal_areas(surface) if remove_metal and materials.names_metal_part(product["material"]) else []
    changed = False
    if metal_parts:
        gltf, binary = materials.keep_metal(gltf, binary, surface, metal_parts)
        changed, remove_metal = True, False
        asset.metrics = {**asset.metrics, "metal_removed": True}
        checks.add("metallic", "warn",
                   f"{metal:.0%} was marked as metal. The store names a metal part: {len(metal_parts)} colour area(s) that are "
                   "metal all over were kept, the rest was cleaned. Look at both.", metal)  # fmt: skip
    elif remove_metal:
        gltf = mesh.without_metal(gltf)
        asset.metrics = {**asset.metrics, "metal_removed": True}
        checks.add("metallic", "warn",
                   f"{metal:.0%} was marked as metal; this product is not metal, so that was taken away. "
                   "Look at any real metal legs or handles.", metal)  # fmt: skip
    else:
        checks.add("metallic", "pass", f"{metal:.0%} metal", metal)

    if materials.names_glass(product["material"], product["title"]):
        clear = materials.see_through_share(surface)
        if clear >= materials.GLASS_LEAST:
            gltf, binary, faces = materials.make_glass(gltf, binary)
            changed = changed or faces > 0
            checks.add("glass", "pass", f"{clear:.0%} of the surface is see-through; the rest stays solid.", clear)
        else:
            checks.add("glass", "warn", "The store names glass, but nothing of the model is see-through.", clear)

    before_paint = mesh.write_glb(mesh.wrap_scene(gltf, matrix), binary) if asset.paint else None
    if asset.paint:
        gltf, binary = paint.repaint(gltf, binary, asset.paint["areas"])
        changed = True
    fitted = mesh.write_glb(mesh.wrap_scene(gltf, matrix), binary)
    try:
        reloaded, _ = _load_scene(fitted)
        flo, fhi = (np.asarray(b, dtype=float) for b in reloaded.bounds)
        fext = fhi - flo
        asset.fitted_extents_m = {"width": float(fext[0]), "height": float(fext[1]), "depth": float(fext[2])}
        checks.add("file_reloads", "pass")
    except Exception as exc:  # noqa: BLE001
        checks.add("file_reloads", "fail", f"The fitted file does not open: {exc}")
        return finish("needs_correction", str(exc))

    if target is not None:
        expected = {"width": target[0], "depth": target[1], "height": target[2]}
        for axis in ("width", "depth", "height"):
            measured, want = asset.fitted_extents_m[axis], expected[axis]
            tol = mesh.tolerance_m(want)
            checks.add(f"extent_{axis}", "pass" if _matches(measured, want) else "fail",
                       f"{measured:.4f} m, product {want:.4f} m (±{tol * 1000:.1f} mm)",
                       {"measured": measured, "expected": want})  # fmt: skip

    _check_looks(checks, db, storage, asset, product, reloaded, quality.sample(reloaded))
    _photo_comparison(checks, db, storage, asset, category, _load_scene(before_paint)[0] if before_paint else reloaded)

    rel = f"assets/{asset.id}.fit.glb"
    storage.write(rel, fitted)
    asset.fit_path = rel

    asset.web_path = asset.web_size_bytes = asset.web_triangles = None
    try:
        light, info, made_by = _light_file(asset, storage, fitted, matrix, remove_metal, target, changed)
    except webmodel.WebModelError as exc:
        checks.add("web_file", "fail", f"The light file for the app could not be made. {exc}")
        return finish("needs_correction", str(exc))
    size = np.subtract(info["max"], info["min"])
    if target is not None and not all(
        _matches(m, w) for m, w in zip(size, (target[0], target[2], target[1]), strict=True)
    ):
        checks.add("web_file", "fail", "The light file lost the product's size: " + " × ".join(f"{v:.3f}" for v in size))
        return finish("needs_correction", "light file has another size")
    asset.web_path = f"assets/{asset.id}.web.glb"
    storage.write(asset.web_path, light)
    asset.web_size_bytes, asset.web_triangles = len(light), int(info["triangles"])
    asset.metrics = {**asset.metrics, "web_made_by": made_by, "web_sha256": hashlib.sha256(light).hexdigest()}
    checks.add("web_file", "pass", "Made, and it opens at the right size.")

    kept = info.get("detail_kept")
    if kept is not None:  # None: the model has no colour texture
        asset.metrics = {**asset.metrics, "detail_kept": kept}
        checks.add("web_detail", "pass" if kept >= settings.web_detail_min else "warn",
                   f"{kept:.0%} of the fine detail" + ("" if kept >= settings.web_detail_min else ": fabric will look flat."), kept)  # fmt: skip

    heavy = asset.web_triangles > settings.web_triangles_max
    checks.add("triangle_budget", "warn" if heavy else "pass",
               f"{asset.web_triangles:,} triangles for the app ({asset.triangles:,} as generated)")  # fmt: skip
    mb = len(light) / 1024**2
    checks.add("file_size", "fail" if mb > settings.web_fail_mb else "warn" if mb > settings.web_warn_mb else "pass",
               f"{mb:.1f} MB for the app ({len(fitted) / 1024**2:.1f} MB as generated)")  # fmt: skip
    finish("needs_correction" if checks.failed() else "in_review")


# ------------------------------------------------------------------------------ the check queue


def claim_next(db: Session) -> Asset | None:
    row = db.execute(
        text(
            "SELECT id FROM studio.assets WHERE status = 'received' "
            "ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1"
        )
    ).first()
    if row is None:
        return None
    asset = db.get(Asset, row[0])
    asset.status = "checking"
    return asset


def check_pending(engine: Engine, storage: Storage, limit: int = 20) -> int:
    """Check models waiting in 'received'. Each in its own transactions; never raises for one model."""
    done = 0
    problem = webmodel.missing()
    if problem:  # this computer's fault, not the models': they wait, and nothing new is generated
        with session_scope(engine) as db:
            db.execute(update(Asset).where(Asset.status == "received").values(check_error=problem))
        return 0
    for _ in range(limit):
        with session_scope(engine) as db:
            asset = claim_next(db)
            asset_id = asset.id if asset else None
        if asset_id is None:
            break
        try:
            with session_scope(engine) as db:
                check_asset(db, storage, db.get(Asset, asset_id))
        except Exception as exc:  # noqa: BLE001 - one broken model must not stop the others
            with session_scope(engine) as db:
                asset = db.get(Asset, asset_id)
                asset.status = "needs_correction"
                asset.checks = []  # no verdict on the model: a person looks (flow.next_try), no new job is made
                asset.check_error = f"{exc.__class__.__name__}: {exc}"
                asset.checked_at = now_utc()
        done += 1
    return done


def release_stuck_checks(db: Session) -> int:
    """A check that never finished (the process stopped) is tried again."""
    cutoff = now_utc() - timedelta(minutes=get_settings().checking_stuck_minutes)
    result = db.execute(
        update(Asset).where(Asset.status == "checking", Asset.updated_at < cutoff).values(status="received")
    )
    return result.rowcount or 0


# ------------------------------------------------------------------------------ a person's decisions


def _dims_changed(db: Session, asset: Asset) -> bool:
    product = get_product(db, asset.product_id)
    if product is None:
        return True
    now = (product["width_cm"], product["depth_cm"], product["height_cm"])
    then = (asset.target_width_cm, asset.target_depth_cm, asset.target_height_cm)
    return any(
        (a is None) != (b is None) or (a is not None and Decimal(str(a)) != Decimal(str(b)))
        for a, b in zip(now, then, strict=True)
    )


def _set_model_status(db: Session, product_id: int) -> None:
    """Keep the scraper's model_status (reserved for the 3D side, its SKILL.md section 12) in step."""
    has_approved = db.scalar(
        select(Asset.id).where(Asset.product_id == product_id, Asset.status == "approved").limit(1)
    )
    values: dict[str, Any] = {"model_status": "verified" if has_approved else "needs_model"}
    if has_approved:
        values["needs_model_refresh"] = False
    db.execute(update(scraper.products).where(scraper.products.c.id == product_id).values(**values))


def needs_stretch_look(asset: Asset) -> bool:
    return any(c["code"] == "scale_distortion" and c["outcome"] == "warn" for c in asset.checks or [])


def review(db: Session, asset: Asset, decision: str, note: str | None, reviewer: str, *,
           reason: str | None = None, stretch_ok: bool = False, front_ok: bool = False) -> None:  # fmt: skip
    if decision == "approve":
        if asset.status not in REVIEWABLE:
            raise JobError(f"Only a checked model waiting for review can be approved; this one is {asset.status}", 409)
        if _dims_changed(db, asset):
            asset.status = "stale"
            raise JobError("The product's size changed after this model was checked. Check it again first.", 409)
        if needs_stretch_look(asset) and not stretch_ok:
            raise JobError("This model was stretched to fit. Compare both shapes and confirm that first.", 409)
        if not front_ok:
            raise JobError("Confirm first that its front faces the “front” label: its size cannot tell.", 409)
        asset.front_confirmed_by = reviewer
        if needs_stretch_look(asset):
            asset.stretch_confirmed_by = reviewer
        asset.status, asset.reject_reason = "approved", None
    elif decision == "reject":
        if asset.status not in ("in_review", "needs_correction", "approved", "stale"):
            raise JobError(f"This model is {asset.status}; it cannot be rejected now", 409)
        if reason is not None and reason not in REJECT_REASONS:
            raise JobError(f"Unknown reason '{reason}'")
        asset.status, asset.reject_reason = "rejected", reason
    else:
        raise JobError("decision must be 'approve' or 'reject'", 422)
    asset.review_note = (note or "").strip() or None
    asset.reviewed_by = reviewer
    asset.reviewed_at = now_utc()
    db.flush()
    _set_model_status(db, asset.product_id)


def turn(asset: Asset, degrees: int) -> None:
    """Turn the model about its vertical axis (front faces +Z) and check it again."""
    if degrees not in (90, 180, 270):
        raise JobError("Turn by 90, 180 or 270 degrees", 422)
    if asset.status in ("checking", "received"):
        raise JobError("This model is being checked; wait a moment", 409)
    asset.yaw_deg = (asset.yaw_deg + degrees) % 360
    asset.status = "received"


def only_its_colours(asset: Asset) -> bool:
    """Refused for its colours and nothing else, and there is a correction a person can look at: no GPU time yet."""
    failed = {c["code"] for c in asset.checks or [] if c["outcome"] == "fail" and c["required"]}
    return failed == {"colour_match"} and bool((asset.photo_match or {}).get("offered")) and not asset.paint


def use_paint(asset: Asset, use: bool, reviewer: str) -> None:
    """The correction of the paint towards the photo, after a person saw before and after. The model is checked again;
    the generated file never changes, so it can always be taken back."""
    if asset.status not in ("in_review", "needs_correction"):
        raise JobError(f"This model is {asset.status}; its colours cannot be changed now", 409)
    if use:
        found = asset.photo_match or {}
        if asset.paint or not found.get("offered"):
            raise JobError("No correction is offered for this model", 409)
        asset.paint = {"areas": found["areas"], "by": reviewer, "at": now_utc().isoformat()}
    elif asset.paint:
        asset.paint = None
    else:
        raise JobError("This model has no correction", 409)
    asset.status = "received"


def mark_stale(db: Session) -> int:
    """Models made for a size the product no longer has. A changed price or stock does not touch them."""
    result = db.execute(
        text(
            "UPDATE studio.assets a SET status = 'stale', updated_at = now() FROM public.products p "
            "WHERE p.id = a.product_id AND a.status IN ('in_review', 'approved', 'needs_correction') AND ("
            "a.target_width_cm IS DISTINCT FROM p.width_cm OR a.target_depth_cm IS DISTINCT FROM p.depth_cm "
            "OR a.target_height_cm IS DISTINCT FROM p.height_cm) RETURNING a.product_id"
        )
    )
    changed = set(result.scalars())
    db.expire_all()
    for product_id in changed:
        _set_model_status(db, product_id)
    return len(changed)


def check_again(asset: Asset) -> None:
    if asset.status == "checking":
        raise JobError("This model is being checked right now", 409)
    asset.status = "received"


def file_sha256(storage: Storage, rel: str) -> str:
    return hashlib.sha256(storage.path(rel).read_bytes()).hexdigest()
