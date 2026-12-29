"""Creating and managing generation jobs, and the engine and worker lists (scope: admin)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import scraper, serializers
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import require_admin, storage_dep
from naqshkaar_dashboard.models import (
    JOB_STATUSES,
    MAX_CANDIDATES,
    ApiKey,
    GenerationEngine,
    GenerationJob,
    Worker,
)
from naqshkaar_dashboard.services import bulk, history, jobs, make
from naqshkaar_dashboard.storage import Storage

router = APIRouter(prefix="/api", tags=["jobs"], dependencies=[Depends(require_admin)])


class JobCreate(BaseModel):
    """Pictures by our own number (`picture_ids`) or by their number on the store's page (`image_ids`). The first is the
    main one."""

    product_id: int
    engine: str
    picture_ids: list[int] = Field(default=[], max_length=8)
    image_ids: list[int] = Field(default=[], max_length=8)
    candidates: int | None = Field(default=None, ge=1, le=MAX_CANDIDATES)
    quality: str | None = None  # fast | normal | best (Settings)
    params: dict[str, Any] = {}
    priority: int = Field(default=0, ge=-100, le=100)

    @model_validator(mode="after")
    def at_least_one(self) -> JobCreate:
        if not self.picture_ids and not self.image_ids:
            raise ValueError("Choose at least one picture")
        return self


def _job_or_404(db: Session, job_id: uuid.UUID) -> GenerationJob:
    job = db.get(GenerationJob, job_id)
    if job is None or job.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such job")
    return job


def _answer(made: make.Made) -> dict[str, Any]:
    """The job, when there is one; and always which of the three it became (services/make.py)."""
    return {**(serializers.job(made.job, detail=True) if made.job else {}), **made.as_json()}


@router.post("/jobs", status_code=status.HTTP_201_CREATED)
def create_job(
    body: JobCreate,
    db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep),
    key: ApiKey = Depends(require_admin),
):
    try:
        ids = body.picture_ids
        if body.image_ids:
            jobs.product_for_a_model(db, body.product_id)
            ids = [*ids, *(p.id for p in make.store_pictures(db, body.product_id, body.image_ids))]
        made = make.ask(
            db, storage, product_id=body.product_id, picture_ids=ids, engine_code=body.engine,
            candidates=body.candidates, params={**bulk.quality_params(db, body.quality), **body.params},
            priority=body.priority, by=key.name,
        )  # fmt: skip
        history.note(db, key.name, "model_asked", product_id=body.product_id, after={"engine": body.engine, "pictures": len(ids)})
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return _answer(made)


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
        "items": [serializers.job(j, product_title=_named(titles, j)) for j in rows],
    }


def _named(titles: dict[int, str], job: GenerationJob) -> str | None:
    title = titles.get(job.product_id)
    return f"{title}: {job.piece}" if title and job.piece else title


def _titles(db: Session, product_ids: set[int]) -> dict[int, str]:
    if not product_ids:
        return {}
    rows = db.execute(
        select(scraper.catalogue.c.id, scraper.catalogue.c.title).where(
            scraper.catalogue.c.id.in_(product_ids)
        )
    )
    return dict(rows.tuples().all())


@router.get("/jobs/{job_id}")
def get_job(job_id: uuid.UUID, db: Session = Depends(get_db)):
    job = _job_or_404(db, job_id)
    return serializers.job(job, detail=True, product_title=_named(_titles(db, {job.product_id}), job))


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: uuid.UUID, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    job = _job_or_404(db, job_id)
    try:
        jobs.cancel_job(job)
        history.note(db, key.name, "job_cancelled", product_id=job.product_id, ref=job.id)
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return serializers.job(job, detail=True)


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_201_CREATED)
def retry_job(
    job_id: uuid.UUID, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
    key: ApiKey = Depends(require_admin),
):  # fmt: skip
    try:
        made = make.again(db, storage, _job_or_404(db, job_id), key.name)
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return _answer(made)


@router.post("/jobs/{job_id}/first")
def move_to_the_front(job_id: uuid.UUID, db: Session = Depends(get_db)):
    """The next free worker takes this one."""
    job = _job_or_404(db, job_id)
    try:
        jobs.first(db, job)
    except jobs.JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return serializers.job(job, detail=True)


@router.get("/job-times")
def how_long(db: Session = Depends(get_db)):
    """How long a model takes, from the jobs that finished: by engine and quality."""
    return {"items": jobs.times(db)}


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
