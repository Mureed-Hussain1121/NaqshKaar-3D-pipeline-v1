"""The Stores page: the scraper's runs, what is held back and why, and its daily run (scope: admin)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import status as http
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import require_admin, storage_dep
from naqshkaar_dashboard.models import ApiKey
from naqshkaar_dashboard.services import stores, tasks
from naqshkaar_dashboard.services.jobs import JobError
from naqshkaar_dashboard.storage import Storage

router = APIRouter(prefix="/api", tags=["stores"], dependencies=[Depends(require_admin)])


class Start(BaseModel):
    way: str = Field(pattern="^(known|all|try)$")


class Decision(BaseModel):
    what: str = Field(pattern="^(price|name|pictures)$")
    accept: bool


def _refuse(exc: JobError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


@router.get("/stores")
def overview(db: Session = Depends(get_db)):
    return stores.overview(db)


@router.get("/stores/doctor")
def doctor(db: Session = Depends(get_db)):
    """The scraper's own check. It asks no store."""
    try:
        return stores.doctor(db)
    except JobError as exc:
        raise _refuse(exc) from exc


@router.get("/stores/held")
def held(code: str = Query(min_length=1, max_length=80), store: str | None = Query(default=None, max_length=40),
         limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0), db: Session = Depends(get_db)):  # fmt: skip
    try:
        return stores.held(db, store, code, limit, offset)
    except JobError as exc:
        raise _refuse(exc) from exc


@router.post("/stores/{store}/run", status_code=http.HTTP_201_CREATED)
def run(store: str, body: Start, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        task = stores.start(db, store, body.way, key.name)
    except JobError as exc:
        raise _refuse(exc) from exc
    db.commit()
    return tasks.as_json(task)


@router.get("/stores/runs/{task_id}/log")
def log(task_id: int, storage: Storage = Depends(storage_dep)):
    return {"lines": stores.log_of(storage.root, task_id)}


@router.post("/products/{product_id}/held-change")
def held_change(product_id: int, body: Decision, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        said = stores.decide(db, product_id, body.what, body.accept, key.name)
    except JobError as exc:
        raise _refuse(exc) from exc
    db.commit()
    return {"message": said}
