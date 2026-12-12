"""Checking generated models, fitting them to the product's real size, and a person's review.

    received --check--> in_review --approve--> approved
                  \\--> needs_correction        \\--reject--> rejected
    any checked model --turn / check again--> received (checked again)
    approved, but the product's size changed since --> stale (check again)

A failed REQUIRED check means needs_correction: such a model can never be approved.
"""

from __future__ import annotations

import hashlib
import io
from datetime import timedelta
from decimal import Decimal
from typing import Any

import numpy as np
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from naqshkaar_dashboard import mesh, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import session_scope
from naqshkaar_dashboard.models import Asset, GenerationJob
from naqshkaar_dashboard.services.jobs import JobError, get_product, now_utc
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
    "triangle_budget": "Light enough for a browser",
    "file_size": "File size",
    "visual_review": "Checked by a person",
}
REQUIRED = {
    "file_readable", "geometry_finite", "geometry_non_degenerate", "embedded_resources",
    "dimensions_available", "scale_distortion", "extent_width", "extent_depth", "extent_height",
    "file_reloads",
}  # fmt: skip
REVIEWABLE = ("in_review",)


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


def check_asset(db: Session, storage: Storage, asset: Asset) -> None:
    """Check one model and write the fitted file. Uses the product's CURRENT size."""
    settings = get_settings()
    product = get_product(db, asset.product_id)
    checks = Checks()
    asset.check_error = None

    def finish(status: str, error: str | None = None) -> None:
        checks.add("visual_review", "pending", "Waiting for a person: approve or reject.")
        asset.checks = checks.items
        asset.status = status
        asset.check_error = error
        asset.checked_at = now_utc()
        if asset.job_id:
            job = db.get(GenerationJob, asset.job_id)
            if job is not None and job.status == "uploaded":
                job.status = "succeeded"

    if product is None:
        checks.add("dimensions_available", "fail", "The product no longer exists.")
        return finish("needs_correction", "product missing")
    asset.target_width_cm = product["width_cm"]
    asset.target_depth_cm = product["depth_cm"]
    asset.target_height_cm = product["height_cm"]

    data = storage.path(asset.glb_path).read_bytes()
    try:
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

    triangles = sum(len(getattr(g, "faces", [])) for g in geometry)
    asset.triangles = triangles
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
        auto = mesh.auto_quarter_turn(float(extent[0]), float(extent[2]), width, depth)
        plan = mesh.plan_fit(lo, hi, width=width, depth=depth, height=height,
                             yaw_deg=(auto + asset.yaw_deg) % 360)  # fmt: skip
        matrix = plan.matrix
        asset.auto_yaw_deg = auto
        asset.scale_factors = plan.factors
        asset.distortion = plan.distortion
        if plan.distortion > settings.distortion_fail:
            checks.add("scale_distortion", "fail",
                       f"Fitting it to the product stretches one side ×{plan.distortion:.2f} more than another: "
                       "the shape does not match. Try turning it 90°, another picture, or another engine.",
                       plan.factors)  # fmt: skip
        elif plan.distortion > settings.distortion_warn:
            checks.add("scale_distortion", "warn",
                       f"Proportions stretched ×{plan.distortion:.2f} to fit; look carefully.", plan.factors)
        else:
            checks.add("scale_distortion", "pass", f"×{plan.distortion:.2f}", plan.factors)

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
            ok = abs(measured - want) <= tol + 1e-9
            checks.add(f"extent_{axis}", "pass" if ok else "fail",
                       f"{measured:.4f} m, product {want:.4f} m (±{tol * 1000:.1f} mm)",
                       {"measured": measured, "expected": want})  # fmt: skip

    checks.add("triangle_budget", "warn" if triangles > settings.triangle_warn else "pass",
               f"{triangles:,} triangles" + (" (heavy for a browser)" if triangles > settings.triangle_warn else ""))
    mb = len(fitted) / 1024**2
    checks.add("file_size", "warn" if mb > settings.model_warn_mb else "pass", f"{mb:.1f} MB")

    rel = f"assets/{asset.id}.fit.glb"
    storage.write(rel, fitted)
    asset.fit_path = rel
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


def review(db: Session, asset: Asset, decision: str, note: str | None, reviewer: str) -> None:
    if decision == "approve":
        if asset.status not in REVIEWABLE:
            raise JobError(f"Only a checked model waiting for review can be approved; this one is {asset.status}", 409)
        if _dims_changed(db, asset):
            asset.status = "stale"
            raise JobError("The product's size changed after this model was checked. Check it again first.", 409)
        asset.status = "approved"
    elif decision == "reject":
        if asset.status not in ("in_review", "needs_correction", "approved", "stale"):
            raise JobError(f"This model is {asset.status}; it cannot be rejected now", 409)
        asset.status = "rejected"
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


def check_again(asset: Asset) -> None:
    if asset.status == "checking":
        raise JobError("This model is being checked right now", 409)
    asset.status = "received"


def file_sha256(storage: Storage, rel: str) -> str:
    return hashlib.sha256(storage.path(rel).read_bytes()).hexdigest()
