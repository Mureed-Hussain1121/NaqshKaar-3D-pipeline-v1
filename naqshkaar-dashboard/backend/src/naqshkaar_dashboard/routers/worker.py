"""The worker protocol (scope: worker). Same endpoints and payloads as the v1 studio, so the existing
generator package, including your TRELLIS.2 worker, connects without any change."""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from naqshkaar_dashboard import glb
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import require_key, storage_dep
from naqshkaar_dashboard.models import ApiKey, GenerationJob
from naqshkaar_dashboard.services import jobs
from naqshkaar_dashboard.storage import Storage

router = APIRouter(prefix="/api/worker", tags=["worker"])
worker_key = require_key("worker")


class WorkerHello(BaseModel):
    worker_id: str = Field(min_length=1, max_length=200)
    engines: list[str] = []
    hostname: str | None = None
    gpu_name: str | None = None
    gpu_vram_gb: float | None = None
    version: str | None = None
    protocol: int = 1  # 2: understands candidates


class WorkerComplete(BaseModel):
    worker_id: str
    meta: dict[str, Any] = {}


class WorkerProgress(BaseModel):
    worker_id: str
    progress: float | None = None
    log: str | None = None


class WorkerFailure(BaseModel):
    worker_id: str
    error: str
    log: str | None = None
    retryable: bool = True


def _held_job(db: Session, job_id: uuid.UUID, worker_id: str) -> GenerationJob:
    try:
        return jobs.get_worker_job(db, job_id, worker_id)
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/hello")
def hello(body: WorkerHello, db: Session = Depends(get_db), key: ApiKey = Depends(worker_key)):
    worker = jobs.register_worker(db, body.model_dump(), key.id)
    db.commit()
    answer = {
        "worker_id": worker.id,
        "poll_seconds": 5,
        "job_stale_minutes": get_settings().job_stale_minutes,
    }
    return {**answer, "protocol": 2} if body.protocol >= 2 else answer


@router.post("/claim")
def claim(body: WorkerHello, db: Session = Depends(get_db), key: ApiKey = Depends(worker_key)):
    jobs.register_worker(db, body.model_dump(), key.id)
    job = jobs.claim_next_job(db, body.worker_id, body.engines)
    if job is None:
        db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    payload = jobs.job_payload(db, job)
    db.commit()
    return payload


@router.post("/jobs/{job_id}/progress")
def progress(
    job_id: uuid.UUID,
    body: WorkerProgress,
    db: Session = Depends(get_db),
    _: ApiKey = Depends(worker_key),
):
    job = _held_job(db, job_id, body.worker_id)
    state = jobs.record_progress(job, body.progress, body.log)
    jobs.touch_worker(db, body.worker_id)
    db.commit()
    return {"status": state, "cancel": state not in jobs.WORKING}


def _glb(db: Session, job: GenerationJob, file: UploadFile) -> bytes:
    """The uploaded bytes, if they are a GLB of an allowed size. Anything else counts as a failed attempt."""
    limit = get_settings().max_mesh_upload_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(
            413,  # the constant's name differs between Starlette versions
            f"GLB is larger than {get_settings().max_mesh_upload_mb} MB",
        )
    try:
        glb.check_glb(data)
    except ValueError as exc:
        jobs.fail_job(job, f"worker uploaded an invalid GLB: {exc}", retryable=True)
        db.commit()
        raise HTTPException(422, str(exc)) from exc
    return data


def _object(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"raw": raw[:2000]}
    return value if isinstance(value, dict) else {"value": value}


@router.post("/jobs/{job_id}/candidates/{number}")
def candidate(
    job_id: uuid.UUID,
    number: int,
    worker_id: str = Form(...),
    meta: str = Form(default="{}"),
    scores: str = Form(default="{}", description="the worker's own scores, a JSON object"),
    file: UploadFile = File(..., description="the master GLB, +Y up, any scale"),
    web: UploadFile | None = File(default=None, description="a light GLB of the same model, same scale"),
    db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep),
    _: ApiKey = Depends(worker_key),
):
    """Protocol 2: one candidate. Send them one by one, then /complete."""
    job = _held_job(db, job_id, worker_id)
    master = _glb(db, job, file)
    light = _glb(db, job, web) if web is not None else None
    try:
        asset = jobs.accept_candidate(
            db, storage, job, number, master, _object(meta), web=light, scores=_object(scores)
        )
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    jobs.touch_worker(db, worker_id)
    db.commit()
    return {"asset_id": str(asset.id), "candidate": asset.candidate, "status": job.status}


@router.post("/jobs/{job_id}/complete")
def complete(
    job_id: uuid.UUID, body: WorkerComplete, db: Session = Depends(get_db), _: ApiKey = Depends(worker_key)
):
    job = _held_job(db, job_id, body.worker_id)
    try:
        jobs.complete_job(db, job, body.meta)
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return {"status": job.status, "candidates": len(job.assets)}


@router.post("/jobs/{job_id}/result")
def result(
    job_id: uuid.UUID,
    worker_id: str = Form(...),
    meta: str = Form(default="{}"),
    file: UploadFile = File(..., description="GLB, +Y up, any scale"),
    db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep),
    _: ApiKey = Depends(worker_key),
):
    """Protocol 1: the one model of this job."""
    job = _held_job(db, job_id, worker_id)
    data = _glb(db, job, file)
    try:
        asset = jobs.accept_result(db, storage, job, data, _object(meta))
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return {"asset_id": str(asset.id), "status": job.status}


@router.post("/jobs/{job_id}/fail")
def fail(
    job_id: uuid.UUID,
    body: WorkerFailure,
    db: Session = Depends(get_db),
    _: ApiKey = Depends(worker_key),
):
    job = _held_job(db, job_id, body.worker_id)
    jobs.fail_job(job, body.error, body.log, body.retryable)
    db.commit()
    return {"status": job.status}


@router.get("/jobs/{job_id}/inputs/{position}")
def job_input(
    job_id: uuid.UUID,
    position: int,
    db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep),
    _: ApiKey = Depends(worker_key),
):
    """An input picture, as PNG. Served only while a worker holds the job."""
    job = db.get(GenerationJob, job_id)
    if job is None or job.status not in jobs.WORKING:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such active job")
    item = next((i for i in job.inputs if i.position == position), None)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"The job has no input {position}")
    path = storage.path(item.stored_path)
    if not path.is_file():
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"Stored picture {item.stored_path} is missing from DATA_DIR",
        )
    return FileResponse(path, media_type="image/png", filename=f"input_{position:02d}.png")
