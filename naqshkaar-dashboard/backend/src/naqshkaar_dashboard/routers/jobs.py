"""Creating and managing generation jobs, and the engine and worker lists (scope: admin)."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import images, scraper, serializers
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import image_client, require_admin, storage_dep
from naqshkaar_dashboard.models import JOB_STATUSES, GenerationEngine, GenerationJob, Worker
from naqshkaar_dashboard.services import jobs
from naqshkaar_dashboard.storage import Storage

router = APIRouter(prefix="/api", tags=["jobs"], dependencies=[Depends(require_admin)])


class JobCreate(BaseModel):
    product_id: int
    engine: str
    image_ids: list[int] = Field(min_length=1, max_length=8)
    params: dict[str, Any] = {}
    priority: int = Field(default=0, ge=-100, le=100)


def _job_or_404(db: Session, job_id: uuid.UUID) -> GenerationJob:
    job = db.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such job")
    return job


@router.post("/jobs", status_code=status.HTTP_201_CREATED)
def create_job(
    body: JobCreate,
    db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep),
    client: httpx.Client = Depends(image_client),
):
    try:
        job = jobs.create_job(
            db,
            storage,
            client,
            product_id=body.product_id,
            engine_code=body.engine,
            image_ids=body.image_ids,
            params=body.params,
            priority=body.priority,
        )
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except images.ImageFetchError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"Could not get a picture from the store: {exc}"
        ) from exc
    db.commit()
    return serializers.job(job, detail=True)


@router.get("/jobs")
def list_jobs(
    db: Session = Depends(get_db),
    status_: str | None = Query(default=None, alias="status"),
    product_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    if status_ is not None and status_ not in JOB_STATUSES:
        raise HTTPException(422, f"Unknown status '{status_}'")
    stmt = select(GenerationJob)
    if status_:
        stmt = stmt.where(GenerationJob.status == status_)
    if product_id is not None:
        stmt = stmt.where(GenerationJob.product_id == product_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.order_by(GenerationJob.created_at.desc()).limit(limit).offset(offset)
    ).all()
    titles = _titles(db, {j.product_id for j in rows})
    return {
        "total": total,
        "items": [serializers.job(j, product_title=titles.get(j.product_id)) for j in rows],
    }


def _titles(db: Session, product_ids: set[int]) -> dict[int, str]:
    if not product_ids:
        return {}
    rows = db.execute(
        select(scraper.products.c.id, scraper.products.c.title).where(
            scraper.products.c.id.in_(product_ids)
        )
    )
    return dict(rows.tuples().all())


@router.get("/jobs/{job_id}")
def get_job(job_id: uuid.UUID, db: Session = Depends(get_db)):
    job = _job_or_404(db, job_id)
    return serializers.job(job, detail=True, product_title=_titles(db, {job.product_id}).get(job.product_id))


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: uuid.UUID, db: Session = Depends(get_db)):
    job = _job_or_404(db, job_id)
    try:
        jobs.cancel_job(job)
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return serializers.job(job, detail=True)


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_201_CREATED)
def retry_job(job_id: uuid.UUID, db: Session = Depends(get_db)):
    try:
        new = jobs.retry_job(db, _job_or_404(db, job_id))
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return serializers.job(new, detail=True)


@router.get("/engines")
def list_engines(db: Session = Depends(get_db)):
    online = jobs.online_workers(db)
    engines = db.scalars(select(GenerationEngine).order_by(GenerationEngine.sort_order)).all()
    return [
        serializers.engine(e, sum(1 for w in online if e.code in (w.engines or [])))
        for e in engines
    ]


@router.get("/workers")
def list_workers(db: Session = Depends(get_db)):
    online = {w.id for w in jobs.online_workers(db)}
    workers = db.scalars(select(Worker).order_by(Worker.last_seen_at.desc())).all()
    return [serializers.worker(w, w.id in online) for w in workers]
