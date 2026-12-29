"""ORM objects -> JSON for the admin API (and the UI in Phase 3)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from naqshkaar_dashboard.models import (
    Asset,
    GenerationEngine,
    GenerationJob,
    ProductPicture,
    Worker,
)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _num(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def job(
    j: GenerationJob, *, detail: bool = False, product_title: str | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(j.id),
        "product_id": j.product_id,
        "product_title": product_title,
        "piece": j.piece,  # of a set; None: the product itself
        "engine": j.engine_code,
        "status": j.status,
        "progress": j.progress,
        "priority": j.priority,
        "attempts": j.attempts,
        "max_attempts": j.max_attempts,
        "worker_id": j.worker_id,
        "error_message": j.error_message,
        "target_dimensions_cm": {
            "width": _num(j.target_width_cm),
            "depth": _num(j.target_depth_cm),
            "height": _num(j.target_height_cm),
            "source": j.dimension_source,
        },
        "asset_id": str(j.asset.id) if j.asset else None,
        "protocol": j.protocol,
        "from_a_raw_photo": j.protocol < 2,  # the old kind: "Try again" removes the background first
        "candidates": j.candidates,
        "asset_ids": [str(a.id) for a in j.assets],
        "inputs": [
            {
                "position": i.position,
                "product_image_id": i.product_image_id,
                "source_url": i.source_url,
                "role": i.role,
                "width_px": i.width_px,
                "height_px": i.height_px,
            }
            for i in j.inputs
        ],
        "created_at": _iso(j.created_at),
        "claimed_at": _iso(j.claimed_at),
        "started_at": _iso(j.started_at),
        "heartbeat_at": _iso(j.heartbeat_at),
        "finished_at": _iso(j.finished_at),
    }
    if detail:
        out.update(params=j.params, runtime_meta=j.runtime_meta, log=j.log)
    return out


def engine(e: GenerationEngine, online: int) -> dict[str, Any]:
    return {
        "code": e.code,
        "display_name": e.display_name,
        "supports_multi_image": e.supports_multi_image,
        "max_input_images": e.max_input_images,
        "min_vram_gb": e.min_vram_gb,
        "default_params": e.default_params,
        "is_enabled": e.is_enabled,
        "notes": e.notes,
        "online_workers": online,
    }


def worker(w: Worker, online: bool) -> dict[str, Any]:
    return {
        "id": w.id,
        "engines": w.engines,
        "hostname": w.hostname,
        "gpu_name": w.gpu_name,
        "gpu_vram_gb": _num(w.gpu_vram_gb),
        "version": w.version,
        "online": online,
        "first_seen_at": _iso(w.first_seen_at),
        "last_seen_at": _iso(w.last_seen_at),
    }


def asset(a: Asset) -> dict[str, Any]:
    from naqshkaar_dashboard.services import assets

    # turning or checking again rewrites the files: a new address, or the browser shows the old model
    version = f"?v={int(a.checked_at.timestamp() * 1000)}" if a.checked_at else ""
    light = (a.metrics or {}).get("web_sha256")  # it can be made again without a new check
    return {
        "id": str(a.id),
        "product_id": a.product_id,
        "piece": a.piece,
        "job_id": str(a.job_id) if a.job_id else None,
        "engine": a.engine_code,
        "status": a.status,
        "size_bytes": a.size_bytes,
        "target_dimensions_cm": {
            "width": _num(a.target_width_cm),
            "depth": _num(a.target_depth_cm),
            "height": _num(a.target_height_cm),
        },
        "runtime_meta": a.runtime_meta,
        "file_url": f"/api/assets/{a.id}/file{version}",  # the fitted file once checked, else the original
        "web_file_url": f"/api/assets/{a.id}/web-file?v={light[:12]}" if a.web_path and light else None,  # what the app loads
        "web_is_current": assets.light_is_current(a),
        "web_size_bytes": a.web_size_bytes,
        "web_triangles": a.web_triangles,
        "candidate": a.candidate,
        "picture_id": a.picture_id,
        "worker_scores": a.worker_scores or {},
        "metrics": a.metrics or {},
        "needs_stretch_look": any(
            c["code"] == "scale_distortion" and c["outcome"] == "warn" for c in a.checks or []
        ),
        "photo_match": a.photo_match,
        "photo_picture_url": f"/api/assets/{a.id}/photo-picture{version}" if a.photo_match else None,
        "paint": a.paint and {"by": a.paint["by"], "at": a.paint["at"]},
        "front_confirmed_by": a.front_confirmed_by,
        "notes": assets.notes(a),  # what "Approve anyway?" shows
        "approved_with": a.approved_with,
        "shown_as_a_box": assets.shown_as_a_box(a),
        "bedding": a.bedding and {k: a.bedding[k] for k in ("colour", "pillows", "add_mattress", "by", "at")},
        "reject_reason": a.reject_reason,
        "uploaded_by": a.uploaded_by,
        "fitted": bool(a.fit_path),
        "checks": a.checks or [],
        "fitted_extents_m": a.fitted_extents_m,
        "scale_factors": a.scale_factors,
        "distortion": a.distortion,
        "yaw_deg": a.yaw_deg,
        "auto_yaw_deg": a.auto_yaw_deg,
        "triangles": a.triangles,
        "checked_at": _iso(a.checked_at),
        "check_error": a.check_error,
        "review_note": a.review_note,
        "reviewed_by": a.reviewed_by,
        "reviewed_at": _iso(a.reviewed_at),
        "created_at": _iso(a.created_at),
    }


def mask_version(p: ProductPicture) -> str:
    """Which outline this is: a save names the one it was made from."""
    return (p.mask_path or "").rsplit("/", 1)[-1][:12]


def picture(p: ProductPicture, asked: list) -> dict[str, Any]:
    """`asked`: the questions about it (services/questions.py)."""
    from naqshkaar_dashboard.services import pictures

    version = (p.cutout_path or "").rsplit("/", 1)[-1][:12]  # a new cut-out gets a new address
    return {
        "id": p.id,
        "product_id": p.product_id,
        "piece": p.piece,
        "source_url": p.source_url,
        "listed": p.listed,
        "width_px": p.width_px,
        "height_px": p.height_px,
        "score": p.score,
        "scores": p.scores or {},
        "original_url": f"/api/pictures/{p.id}/original" if p.stored_path else None,
        "cutout_url": f"/api/pictures/{p.id}/cutout?v={version}" if p.cutout_path else None,
        "mask_url": f"/api/pictures/{p.id}/mask?v={version}" if p.mask_path else None,
        "mask_version": mask_version(p),
        "corners": (p.cutout_meta or {}).get("corners"),
        "made_by": (p.cutout_meta or {}).get("made_by"),
        "edited_by": (p.cutout_meta or {}).get("edited_by"),
        "chosen": p.chosen,
        "chosen_by": p.chosen_by,
        "accepted_by": p.accepted_by,
        "ai_mark": p.ai_mark,
        "asks_about_set": any(q.code == "set" and not q.answered for q in asked),
        "problems": pictures.problems(p, asked),
        "error": p.error,
        "origin": p.origin,
        "file_name": p.file_name,
        "added_by": p.added_by,
        "mark": "main" if p.chosen else p.mark,
        "position": p.position,
    }
