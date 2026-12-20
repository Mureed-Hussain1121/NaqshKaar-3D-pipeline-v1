"""The 3D generation job queue: database-backed, pull model.

GPU workers never touch the database. They poll the worker API with a key, download their input
pictures over HTTP and upload one GLB, so a worker can run on another machine, behind NAT, or on
Colab. Claims use SELECT ... FOR UPDATE SKIP LOCKED, so any number of workers can poll safely.

    queued -> claimed -> running -> uploaded (-> succeeded, Phase 4)
                 '-- error or lost heartbeat --> queued again until max_attempts, then failed
    queued / claimed / running -> cancelled (by a person)
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from PIL import Image
from sqlalchemy import RowMapping, func, select, text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import images, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import (
    ACTIVE_JOB_STATUSES,
    MAX_CANDIDATES,
    Asset,
    GenerationEngine,
    GenerationJob,
    JobInput,
    ProductPicture,
    Worker,
)
from naqshkaar_dashboard.services import questions
from naqshkaar_dashboard.storage import Storage

MAX_LOG_CHARS = 60_000
WORKING = ("claimed", "running")  # a worker holds the job
RETRYABLE_FROM = ("failed", "cancelled", "uploaded", "succeeded")


class JobError(Exception):
    """A request the queue refuses. `status` is the HTTP status the API answers with."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def now_utc() -> datetime:
    return datetime.now(UTC)


def _append_log(job: GenerationJob, line: str | None) -> None:
    if line:
        job.log = ((job.log or "") + line.rstrip() + "\n")[-MAX_LOG_CHARS:]


def get_product(db: Session, product_id: int) -> RowMapping | None:
    return (
        db.execute(select(scraper.products).where(scraper.products.c.id == product_id))
        .mappings()
        .first()
    )


def _snapshot_dimensions(job: GenerationJob, product: RowMapping) -> None:
    job.target_width_cm = product["width_cm"]
    job.target_depth_cm = product["depth_cm"]
    job.target_height_cm = product["height_cm"]
    job.dimension_source = product["dimension_source"]


# ------------------------------------------------------------------------------ creating jobs


def create_job(
    db: Session,
    storage: Storage,
    client: httpx.Client,
    *,
    product_id: int,
    engine_code: str,
    image_ids: list[int],
    params: dict[str, Any] | None = None,
    priority: int = 0,
) -> GenerationJob:
    """Validate the request, copy the chosen pictures into storage as PNG, then queue the job.

    Pictures are downloaded BEFORE anything is written, so a picture the store no longer serves
    produces a clear error and no half-made job."""
    settings = get_settings()
    product = get_product(db, product_id)
    if product is None:
        raise JobError(f"No product with id {product_id}", 404)
    if not product["is_active"]:
        raise JobError("This product is no longer listed by the store (inactive)", 409)
    if not questions.set_is_settled(db, product):
        raise JobError(questions.SET_REFUSED, 409)

    engine = db.get(GenerationEngine, engine_code)
    if engine is None or not engine.is_enabled:
        raise JobError(f"Engine '{engine_code}' is not available")
    if not image_ids:
        raise JobError("Choose at least one picture")
    if len(set(image_ids)) != len(image_ids):
        raise JobError("The same picture was chosen twice")
    if len(image_ids) > engine.max_input_images:
        raise JobError(
            f"{engine.display_name} uses at most {engine.max_input_images} picture(s), but "
            f"{len(image_ids)} were chosen. Choose fewer: extra pictures would be ignored silently."
        )

    rows = (
        db.execute(select(scraper.product_images).where(scraper.product_images.c.id.in_(image_ids)))
        .mappings()
        .all()
    )
    by_id = {row["id"]: row for row in rows}
    ordered: list[RowMapping] = []
    for image_id in image_ids:
        row = by_id.get(image_id)
        if row is None or row["product_id"] != product_id:
            raise JobError(f"Picture {image_id} does not belong to product {product_id}")
        ordered.append(row)

    limit = settings.max_input_image_mb * 1024 * 1024
    prepared: list[tuple[RowMapping, images.PreparedImage, str]] = []
    for row in ordered:
        picture = images.to_png(images.fetch(row["source_url"], client, limit))
        rel = f"inputs/{picture.sha256}.png"  # content-addressed: one copy however many jobs use it
        if not storage.exists(rel):
            storage.write(rel, picture.png)
        prepared.append((row, picture, rel))

    job = GenerationJob(
        product_id=product_id,
        engine_code=engine.code,
        status="queued",
        priority=priority,
        params={**(engine.default_params or {}), **(params or {})},
        attempts=0,
        max_attempts=settings.job_max_attempts,
        progress=0.0,
        runtime_meta={},
        log="",
    )
    _snapshot_dimensions(job, product)
    job.inputs = [
        JobInput(
            position=position,
            product_image_id=row["id"],
            source_url=row["source_url"],
            stored_path=rel,
            sha256=picture.sha256,
            width_px=picture.width,
            height_px=picture.height,
            view_angle="unknown",
            role="primary" if row["is_primary"] else "gallery",
        )
        for position, (row, picture, rel) in enumerate(prepared)
    ]
    _append_log(
        job,
        f"[dashboard] queued for '{product['title']}' with {engine.code} and "
        f"{len(prepared)} picture(s)",
    )
    db.add(job)
    db.flush()
    return job


def create_picture_job(
    db: Session,
    storage: Storage,
    *,
    picture: ProductPicture,
    engine_code: str,
    candidates: int | None = None,
    params: dict[str, Any] | None = None,
    priority: int = 0,
    note: str = "",
) -> GenerationJob:
    """A protocol 2 job: the worker gets the cut-out of one picture and may send several candidates."""
    product = get_product(db, picture.product_id)
    if product is None:
        raise JobError(f"No product with id {picture.product_id}", 404)
    if not product["is_active"]:
        raise JobError("This product is no longer listed by the store (inactive)", 409)
    if not questions.set_is_settled(db, product, picture):
        raise JobError(questions.SET_REFUSED, 409)
    waiting = questions.open_ones(questions.of(db, [picture])[picture.id])
    if waiting:
        raise JobError("A person has to look at this picture first. " + " ".join(q.text for q in waiting), 409)
    engine = db.get(GenerationEngine, engine_code)
    if engine is None or not engine.is_enabled:
        raise JobError(f"Engine '{engine_code}' is not available")
    if not picture.cutout_path or not storage.exists(picture.cutout_path):
        raise JobError("The picture has no cut-out yet", 409)
    count = get_settings().candidates if candidates is None else candidates
    if not 1 <= count <= MAX_CANDIDATES:
        raise JobError(f"Between 1 and {MAX_CANDIDATES} candidates")
    with Image.open(storage.path(picture.cutout_path)) as img:
        width, height = img.size
    job = GenerationJob(
        product_id=picture.product_id, engine_code=engine.code, status="queued", priority=priority,
        protocol=2, candidates=count, picture_id=picture.id,
        params={**(engine.default_params or {}), **(params or {})},
        attempts=0, max_attempts=get_settings().job_max_attempts, progress=0.0, runtime_meta={}, log="",
    )  # fmt: skip
    _snapshot_dimensions(job, product)
    more = _further_cutouts(db, storage, picture) if job.params.get("several_pictures") else []
    if job.params.get("several_pictures") and not more:
        raise JobError("Several pictures were asked for, but no other picture of this product has a cut-out", 409)
    sizes = [(width, height)]
    for other in more:
        with Image.open(storage.path(other.cutout_path)) as img:
            sizes.append(img.size)
    job.inputs = [
        JobInput(
            position=position, product_image_id=None, source_url=p.source_url, stored_path=p.cutout_path,
            sha256=Path(p.cutout_path).stem, width_px=size[0], height_px=size[1], view_angle="unknown",
            role="cutout",
        )
        for position, (p, size) in enumerate(zip([picture, *more], sizes, strict=True))
    ]  # fmt: skip
    _append_log(
        job,
        f"[dashboard] queued for '{product['title']}' with {engine.code}: the cut-out of picture "
        f"{picture.position + 1}, {count} candidate(s){'. ' + note if note else ''}",
    )
    db.add(job)
    db.flush()
    return job


def _further_cutouts(db: Session, storage: Storage, picture: ProductPicture) -> list[ProductPicture]:
    """Up to three other pictures of the same product (one product is one colour) whose cut-outs raise no question."""
    from naqshkaar_dashboard.services import pictures  # it builds on this module

    rows = db.scalars(
        select(ProductPicture)
        .where(ProductPicture.product_id == picture.product_id, ProductPicture.id != picture.id,
               ProductPicture.cutout_path.is_not(None))
        .order_by(ProductPicture.score.desc().nulls_last(), ProductPicture.position)
    ).all()  # fmt: skip
    asked = questions.of(db, list(rows))
    return [p for p in rows if not pictures.problems(p, asked[p.id]) and storage.exists(p.cutout_path)][:3]


def cancel_job(job: GenerationJob) -> None:
    if job.status not in ACTIVE_JOB_STATUSES:
        raise JobError(f"The job is already {job.status}", 409)
    job.status = "cancelled"
    job.finished_at = now_utc()
    _append_log(job, "[dashboard] cancelled")


def retry_job(db: Session, job: GenerationJob) -> GenerationJob:
    """Run a finished job again as a NEW job: same engine, parameters and stored pictures, but the
    product's CURRENT dimensions."""
    if job.status not in RETRYABLE_FROM:
        raise JobError(f"Only a finished job can be run again; this one is {job.status}", 409)
    product = get_product(db, job.product_id)
    if product is None:
        raise JobError(f"Product {job.product_id} no longer exists", 404)
    picture = db.get(ProductPicture, job.picture_id) if job.picture_id else None
    if not questions.set_is_settled(db, product, picture):
        raise JobError(questions.SET_REFUSED, 409)
    new = GenerationJob(
        product_id=job.product_id,
        engine_code=job.engine_code,
        status="queued",
        priority=job.priority,
        params=dict(job.params or {}),
        protocol=job.protocol,
        candidates=job.candidates,
        picture_id=job.picture_id,
        attempts=0,
        max_attempts=get_settings().job_max_attempts,
        progress=0.0,
        runtime_meta={},
        log="",
    )
    _snapshot_dimensions(new, product)
    new.inputs = [
        JobInput(
            position=i.position,
            product_image_id=i.product_image_id,
            source_url=i.source_url,
            stored_path=i.stored_path,
            sha256=i.sha256,
            width_px=i.width_px,
            height_px=i.height_px,
            view_angle=i.view_angle,
            role=i.role,
        )
        for i in job.inputs
    ]
    _append_log(new, f"[dashboard] re-run of job {job.id}")
    db.add(new)
    db.flush()
    return new


# ------------------------------------------------------------------------------ worker protocol


def register_worker(db: Session, data: dict[str, Any], api_key_id: int | None) -> Worker:
    worker = db.get(Worker, data["worker_id"])
    if worker is None:
        worker = Worker(id=data["worker_id"])
        db.add(worker)
    worker.engines = list(data.get("engines") or [])
    worker.hostname = data.get("hostname")
    worker.gpu_name = data.get("gpu_name")
    worker.gpu_vram_gb = data.get("gpu_vram_gb")
    worker.version = data.get("version")
    worker.api_key_id = api_key_id
    worker.last_seen_at = now_utc()
    return worker


def touch_worker(db: Session, worker_id: str) -> None:
    """A worker busy with a long job only sends heartbeats; they keep it shown as online."""
    worker = db.get(Worker, worker_id)
    if worker is not None:
        worker.last_seen_at = now_utc()


def claim_next_job(db: Session, worker_id: str, engines: list[str]) -> GenerationJob | None:
    """Atomically take the highest-priority, oldest queued job this worker can run."""
    if not engines:
        return None
    # Raw SQL with FOR UPDATE OF j: the lock must name the job table only (see models.py).
    row = db.execute(
        text(
            """
            SELECT j.id FROM studio.generation_jobs j
            JOIN studio.engines e ON e.code = j.engine_code AND e.is_enabled
            WHERE j.status = 'queued' AND j.engine_code = ANY(CAST(:engines AS text[]))
            ORDER BY j.priority DESC, j.created_at
            FOR UPDATE OF j SKIP LOCKED
            LIMIT 1
            """
        ),
        {"engines": list(engines)},
    ).first()
    if row is None:
        return None
    job = db.get(GenerationJob, row[0])
    assert job is not None
    now = now_utc()
    job.status = "claimed"
    job.worker_id = worker_id
    job.attempts += 1
    job.claimed_at = job.heartbeat_at = now
    job.progress = 0.0
    _append_log(
        job, f"[dashboard] claimed by {worker_id} (attempt {job.attempts}/{job.max_attempts})"
    )
    return job


def category_slug(db: Session, category_id: int | None) -> str | None:
    if category_id is None:
        return None
    return db.scalar(
        select(scraper.categories.c.slug).where(scraper.categories.c.id == category_id)
    )


def job_payload(db: Session, job: GenerationJob) -> dict[str, Any]:
    """What a worker receives. Protocol 2 only ADDS to the v1 studio's shape, so a v1 worker can take any job: it
    sends one model through /result and never looks at the new fields. A protocol 1 job looks exactly as before."""
    product = get_product(db, job.product_id) or {}
    dims = {
        axis: (float(value) / 100 if value is not None else None)
        for axis, value in (
            ("width", job.target_width_cm),
            ("depth", job.target_depth_cm),
            ("height", job.target_height_cm),
        )
    }
    payload: dict[str, Any] = {
        "job_id": str(job.id),
        "engine": job.engine_code,
        "params": job.params or {},
        "attempt": job.attempts,
        "inputs": [
            {
                "image_id": str(i.product_image_id) if i.product_image_id is not None else None,
                "position": i.position,
                "url": f"/api/worker/jobs/{job.id}/inputs/{i.position}",
                "view_angle": i.view_angle,
                "role": i.role,
                "filename": f"input_{i.position:02d}.png",
            }
            for i in job.inputs
        ],
        "product": {
            "product_id": job.product_id,
            "name": product.get("title"),
            "category": category_slug(db, product.get("category_id")),
            "placement_type": product.get("placement_type"),
        },
        "target_dimensions_m": dims if any(v is not None for v in dims.values()) else None,
    }
    if job.protocol >= 2:
        settings = get_settings()
        payload.update(
            protocol=job.protocol,
            candidates=job.candidates,
            candidates_done=sorted(a.candidate for a in job.assets),  # kept from an attempt that broke off
            limits={
                "max_stretch": settings.distortion_fail,
                "web_triangles": settings.web_triangles,
                "web_texture_px": settings.web_texture_px,
                "web_max_mb": settings.web_fail_mb,
            },
        )
        payload["product"].update(material=product.get("material"), color=product.get("color"))
    return payload


def get_worker_job(db: Session, job_id: uuid.UUID, worker_id: str) -> GenerationJob:
    """The job, only if this worker holds it. Another worker's (or a re-queued) job is 404."""
    job = db.get(GenerationJob, job_id)
    if job is None or job.worker_id != worker_id:
        raise JobError("Job not found for this worker", 404)
    return job


def record_progress(job: GenerationJob, progress: float | None, log: str | None) -> str:
    """Store a heartbeat. Returns the job's status: anything but claimed/running tells the worker
    to stop (cancelled by a person, or failed meanwhile)."""
    if job.status not in WORKING:
        return job.status
    if job.status == "claimed":
        job.status = "running"
        job.started_at = now_utc()
    job.heartbeat_at = now_utc()
    if progress is not None:
        job.progress = max(0.0, min(100.0, float(progress)))
    _append_log(job, log)
    return job.status


def accept_result(
    db: Session, storage: Storage, job: GenerationJob, data: bytes, meta: dict[str, Any]
) -> Asset:
    """Protocol 1: one model, and the job is done. The caller has already checked it is a GLB."""
    asset = accept_candidate(db, storage, job, 0, data, meta)
    complete_job(db, job, meta)
    return asset


def complete_job(db: Session, job: GenerationJob, meta: dict[str, Any] | None = None) -> None:
    """The worker has sent all it made. At least one candidate must have arrived."""
    if job.status not in WORKING:
        raise JobError(f"The job is {job.status}; no result was expected", 409)
    db.flush()
    db.refresh(job, ["assets"])
    if not job.assets:
        raise JobError("No candidate was sent for this job", 409)
    job.status = "uploaded"
    job.progress = 100.0
    job.heartbeat_at = job.finished_at = now_utc()
    job.runtime_meta = {**(job.runtime_meta or {}), **(meta or {})}
    db.flush()
    settle(db, job)


def settle(db: Session, job: GenerationJob) -> None:
    """An uploaded job has succeeded once every candidate is checked."""
    waiting = db.scalar(
        select(func.count())
        .select_from(Asset)
        .where(Asset.job_id == job.id, Asset.status.in_(("received", "checking")))
    )
    if job.status == "uploaded" and not waiting:
        job.status = "succeeded"


def accept_candidate(
    db: Session, storage: Storage, job: GenerationJob, candidate: int, data: bytes, meta: dict[str, Any],
    *, web: bytes | None = None, scores: dict[str, Any] | None = None,
) -> Asset:  # fmt: skip
    """Store one candidate. Sending the same one again (the answer got lost) changes nothing."""
    if job.status not in WORKING:
        raise JobError(f"The job is {job.status}; no result was expected", 409)
    if not 0 <= candidate < job.candidates:
        raise JobError(f"This job asked for {job.candidates} candidate(s): number {candidate} is not one of them")
    sha256 = hashlib.sha256(data).hexdigest()
    known = db.scalar(select(Asset).where(Asset.job_id == job.id, Asset.candidate == candidate))
    if known is not None:
        if known.sha256 != sha256:
            raise JobError(f"Candidate {candidate} was already sent, with another file", 409)
        return known
    asset_id = uuid.uuid4()
    rel = f"assets/{asset_id}.glb"
    storage.write(rel, data)
    asset = Asset(
        id=asset_id,
        product_id=job.product_id,
        job_id=job.id,
        candidate=candidate,
        picture_id=job.picture_id,
        worker_scores=scores or {},
        metrics={},
        engine_code=job.engine_code,
        status="received",
        glb_path=rel,
        size_bytes=len(data),
        sha256=sha256,
        target_width_cm=job.target_width_cm,
        target_depth_cm=job.target_depth_cm,
        target_height_cm=job.target_height_cm,
        runtime_meta=meta or {},
    )
    if web is not None:
        asset.worker_web_path = f"assets/{asset_id}.worker-web.glb"
        storage.write(asset.worker_web_path, web)
    db.add(asset)
    if job.status == "claimed":
        job.status, job.started_at = "running", now_utc()
    job.heartbeat_at = now_utc()
    job.progress = max(job.progress or 0.0, 100.0 * (candidate + 1) / job.candidates - 1)
    _append_log(job, f"[dashboard] received {len(data):,}-byte GLB as asset {asset_id}")
    db.flush()
    return asset


def fail_job(
    job: GenerationJob, error: str, log: str | None = None, retryable: bool = True
) -> None:
    """Record a failure: back to the queue while attempts remain, otherwise failed for good.
    A job nobody holds any more (cancelled, already finished) only gets the log lines."""
    _append_log(job, log)
    _append_log(job, f"[worker] error: {error}")
    if job.status not in WORKING:
        return
    job.error_message = error[:4000]
    if retryable and job.attempts < job.max_attempts:
        job.status = "queued"
        job.worker_id = None
        job.progress = 0.0
        job.claimed_at = job.heartbeat_at = None
        _append_log(job, f"[dashboard] re-queued ({job.attempts}/{job.max_attempts} attempts used)")
    else:
        job.status = "failed"
        job.finished_at = now_utc()
        _append_log(job, "[dashboard] failed for good" + ("" if retryable else " (not retryable)"))


def requeue_stale_jobs(db: Session, now: datetime | None = None) -> int:
    """Jobs whose worker went silent (crash, reboot, lost network) go back to the queue."""
    minutes = get_settings().job_stale_minutes
    cutoff = (now or now_utc()) - timedelta(minutes=minutes)
    ids = (
        db.execute(
            text(
                "SELECT id FROM studio.generation_jobs "
                "WHERE status IN ('claimed', 'running') AND heartbeat_at < :cutoff "
                "FOR UPDATE SKIP LOCKED"
            ),
            {"cutoff": cutoff},
        )
        .scalars()
        .all()
    )
    for job_id in ids:
        job = db.get(GenerationJob, job_id)
        if job is not None:
            fail_job(job, f"no heartbeat from {job.worker_id} for {minutes} min", retryable=True)
    return len(ids)


# ------------------------------------------------------------------------------ status


def online_workers(db: Session) -> list[Worker]:
    cutoff = now_utc() - timedelta(seconds=get_settings().worker_online_seconds)
    return list(db.scalars(select(Worker).where(Worker.last_seen_at >= cutoff)))
