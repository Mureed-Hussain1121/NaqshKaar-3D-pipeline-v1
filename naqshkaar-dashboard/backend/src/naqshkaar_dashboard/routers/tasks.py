"""The dashboard's own long work: what waits, what runs, what came of it (scope: admin)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import require_admin
from naqshkaar_dashboard.models import ApiKey, Task
from naqshkaar_dashboard.services import tasks
from naqshkaar_dashboard.services.jobs import JobError

router = APIRouter(prefix="/api/tasks", tags=["tasks"], dependencies=[Depends(require_admin)])


def _task(db: Session, task_id: int, lock: bool = False) -> Task:
    task = db.get(Task, task_id, with_for_update=lock)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such task")
    return task


@router.get("")
def list_tasks(limit: int = Query(default=30, ge=1, le=200), db: Session = Depends(get_db)):
    return {"items": [tasks.as_json(t) for t in tasks.last(db, limit)]}


@router.get("/{task_id}")
def get_task(task_id: int, db: Session = Depends(get_db)):
    return tasks.as_json(_task(db, task_id))


@router.post("/{task_id}/cancel")
def cancel(task_id: int, db: Session = Depends(get_db)):
    task = _task(db, task_id, lock=True)
    try:
        tasks.cancel(db, task)
    except JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return tasks.as_json(task)


@router.post("/{task_id}/again", status_code=status.HTTP_201_CREATED)
def again(task_id: int, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    task = _task(db, task_id, lock=True)
    try:
        tasks.again(db, task, key.name)
    except JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return tasks.as_json(task)
