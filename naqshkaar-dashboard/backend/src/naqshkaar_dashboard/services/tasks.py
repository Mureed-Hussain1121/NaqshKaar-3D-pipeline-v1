"""Long work the dashboard does itself: one task at a time, with progress, a message, cancel and try again.

    queued -> running -> done | failed | cancelled
    running, and the server stopped -> queued again: it goes on where it was

A task is a list of items (products, pictures, models). An item is finished in the same transaction as the note that it
is finished, so a task that is stopped at any point never does an item twice. Handlers live beside what they do and are
registered with `@handler`; they get a `Run` and nothing else.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from naqshkaar_dashboard import machine
from naqshkaar_dashboard.db import session_scope
from naqshkaar_dashboard.models import Task
from naqshkaar_dashboard.services.jobs import JobError, now_utc
from naqshkaar_dashboard.storage import Storage

log = logging.getLogger(__name__)

ACTIVE = ("queued", "running")
_LOCK = 726002  # one runner for this database, however many dashboards are open


class Cancelled(Exception):
    """A person pressed Cancel. What is finished stays finished."""


class Problem(Exception):
    """The task cannot go on. The message is for the person."""


Handler = Callable[["Run"], str | None]
HANDLERS: dict[str, Handler] = {}


def handler(kind: str) -> Callable[[Handler], Handler]:
    def add(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return add


class Run:
    """What a handler works with."""

    def __init__(self, engine: Engine, storage: Storage, task: Task, sleep: Callable[[float], None] = time.sleep):
        self.engine, self.storage, self.id = engine, storage, task.id
        self.kind, self.params, self.by = task.kind, dict(task.params or {}), task.created_by or "dashboard"
        self._finished = set(task.finished_items or [])
        self._failed: set[str] = set()
        self.started_at = task.started_at or now_utc()  # the first time, also after a restart
        self._sleep = sleep
        self.problems: list[str] = []
        self.result: dict[str, Any] = {}  # what the page may want to know: {"job_id": ...}

    def left(self, items: Iterable[Any]) -> list[Any]:
        """The items that are not finished yet (a task that goes on after a restart)."""
        return [i for i in items if str(i) not in self._finished]

    @property
    def at(self) -> int:
        """How many items were gone through, well or badly."""
        return len(self._finished | self._failed)

    def was_done(self, item: Any) -> bool:
        return str(item) in self._finished

    def say(self, message: str, done: float | None = None, total: float | None = None) -> None:
        values: dict[str, Any] = {"message": message[:1000], "heartbeat_at": now_utc()}
        if done is not None and total:
            values["progress"] = max(0.0, min(100.0, 100.0 * done / total))
        with session_scope(self.engine) as db:
            stop = db.execute(
                update(Task).where(Task.id == self.id).values(**values).returning(Task.cancel_requested)
            ).scalar_one()
        if stop:
            raise Cancelled

    def check(self) -> None:
        """Has a person pressed Cancel?"""
        with session_scope(self.engine) as db:
            if db.scalar(select(Task.cancel_requested).where(Task.id == self.id)):
                raise Cancelled

    @contextmanager
    def item(self, key: Any) -> Iterator[Session]:
        """One item: its work and the note that it is finished are saved together, or neither is. One that went wrong is
        not finished: "Try again" does it again."""
        with session_scope(self.engine) as db:
            yield db
            if str(key) in self._failed:
                return
            db.flush()
            db.execute(
                text("UPDATE studio.tasks SET finished_items = finished_items || to_jsonb(CAST(:key AS text)), "
                     "heartbeat_at = now() WHERE id = :id"), {"key": str(key), "id": self.id})  # fmt: skip
        self._finished.add(str(key))

    def went_wrong(self, line: str, item: Any = None) -> None:
        """One item failed; the others go on. Shown when the task ends."""
        if item is not None:
            self._failed.add(str(item))
        if line not in self.problems:
            self.problems.append(line[:500])

    def wait_for_room(self, need_memory_gb: float) -> None:
        """Before something heavy: wait until there is memory and disk for it, and say so."""
        while (why := machine.short_of(need_memory_gb, self.storage.root)) is not None:
            self.say(why)
            self._sleep(10)

    def pause(self, seconds: float) -> None:
        """Sleep in short steps, so Cancel is noticed."""
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            self._sleep(min(left, 2.0))
            self.check()


# ------------------------------------------------------------------------------ asking for work


def add(db: Session, kind: str, title: str, params: dict[str, Any], by: str | None, *, key: str | None = None) -> Task:
    """Put work in the queue. `key`: the same work asked for twice while it waits or runs is the same task."""
    if kind not in HANDLERS:
        raise JobError(f"Unknown task '{kind}'")
    if key is not None:
        db.execute(text("SELECT pg_advisory_xact_lock(726003, hashtext(:key))"), {"key": key})
        same = db.scalar(select(Task).where(Task.key == key, Task.status.in_(ACTIVE), ~Task.cancel_requested).limit(1))
        if same is not None:
            return same
    task = Task(kind=kind, title=title[:300], params=params, created_by=by, key=key, status="queued", progress=0.0,
                message="Waiting for its turn", finished_items=[], result={}, cancel_requested=False)  # fmt: skip
    db.add(task)
    db.flush()
    return task


def cancel(db: Session, task: Task) -> None:
    if task.status not in ACTIVE:
        raise JobError(f"This is already {task.status}", 409)
    task.cancel_requested = True
    if task.status == "queued":
        task.status, task.message, task.finished_at = "cancelled", "Cancelled before it started", now_utc()
    else:
        task.message = "Stopping after this step"


def again(db: Session, task: Task, by: str | None) -> Task:
    """Try a failed or cancelled task again. What it had finished is not repeated."""
    if task.status not in ("failed", "cancelled"):
        raise JobError(f"Only a failed or cancelled task can be tried again; this one is {task.status}", 409)
    if task.key is not None:
        db.execute(text("SELECT pg_advisory_xact_lock(726003, hashtext(:key))"), {"key": task.key})
        if db.scalar(select(Task.id).where(Task.key == task.key, Task.status.in_(ACTIVE)).limit(1)):
            raise JobError("The same work is waiting or running already", 409)
    task.status, task.cancel_requested, task.error, task.finished_at = "queued", False, None, None
    task.message, task.created_by, task.result = "Waiting for its turn", by or task.created_by, {}
    task.params = {**(task.params or {}), "attempt": int((task.params or {}).get("attempt") or 0) + 1}
    return task


# ------------------------------------------------------------------------------ doing it


def recover(db: Session) -> int:
    """Tasks a stopped server left behind go back to the queue. Call only while holding the runner's lock."""
    found = db.execute(
        update(Task).where(Task.status == "running")
        .values(status="queued", message="The dashboard was restarted; it goes on where it was")
        .returning(Task.id)
    ).all()  # fmt: skip
    return len(found)


def run_next(engine: Engine, storage: Storage, *, sleep: Callable[[float], None] = time.sleep) -> int | None:
    """Do the oldest waiting task. Returns its number, or None when there is nothing to do."""
    with session_scope(engine) as db:
        task = db.scalar(
            select(Task).where(Task.status == "queued").order_by(Task.created_at, Task.id)
            .limit(1).with_for_update(skip_locked=True)
        )  # fmt: skip
        if task is None:
            return None
        task.status, task.started_at, task.heartbeat_at = "running", task.started_at or now_utc(), now_utc()
        task.message = "Starting"
    run = Run(engine, storage, task, sleep)
    values: dict[str, Any]
    try:
        message = HANDLERS[task.kind](run)
        failed = bool(run.problems) and message is None
        values = {"status": "failed" if failed else "done", "progress": 100.0,
                  "message": message or ("Done" if not failed else "Nothing could be done")}  # fmt: skip
        if run.problems:
            values["error"] = "\n".join(run.problems)[:4000]
    except Cancelled:
        values = {"status": "cancelled", "message": "Cancelled. What was finished stays."}
    except (Problem, JobError) as exc:
        values = {"status": "failed", "message": "It stopped", "error": str(exc)[:4000]}
    except Exception as exc:  # noqa: BLE001 - one broken task must not stop the runner
        log.exception("task %s (%s) failed", task.id, task.kind)
        values = {"status": "failed", "message": "It stopped", "error": f"{exc.__class__.__name__}: {exc}"[:4000]}
    with session_scope(engine) as db:
        ended = db.get(Task, task.id)
        for name, value in values.items():
            setattr(ended, name, value)
        ended.result = {**(ended.result or {}), **run.result, "problems": run.problems}
        ended.finished_at = now_utc()
    return task.id


class Runner(threading.Thread):
    """The server's own worker for tasks. Stops after the current item when the server stops."""

    def __init__(self, engine: Engine, storage: Storage, interval: float = 2.0):
        super().__init__(name="tasks", daemon=True)
        self.engine, self.storage, self.interval = engine, storage, interval
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                    if not conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _LOCK}).scalar():
                        self.stopping.wait(10)  # another dashboard does the tasks
                        continue
                    with session_scope(self.engine) as db:
                        recover(db)
                    while not self.stopping.is_set():
                        conn.execute(text("SELECT 1"))  # the lock lives as long as this connection
                        if run_next(self.engine, self.storage, sleep=self._sleep) is None:
                            self.stopping.wait(self.interval)
            except Exception:  # noqa: BLE001 - the database went away: try again
                log.exception("the task runner lost the database; it tries again")
                self.stopping.wait(10)

    def _sleep(self, seconds: float) -> None:
        self.stopping.wait(seconds)


def last(db: Session, limit: int = 30) -> list[Task]:
    active = db.scalars(select(Task).where(Task.status.in_(ACTIVE)).order_by(Task.created_at)).all()
    ended = db.scalars(select(Task).where(Task.status.not_in(ACTIVE)).order_by(Task.finished_at.desc()).limit(limit)).all()
    return [*active, *ended]


def as_json(task: Task) -> dict[str, Any]:
    def when(value: datetime | None) -> str | None:
        return value.isoformat() if value else None

    return {
        "id": task.id, "kind": task.kind, "title": task.title, "status": task.status,
        "progress": round(task.progress or 0.0, 1), "message": task.message, "error": task.error,
        "cancel_requested": task.cancel_requested, "finished": len(task.finished_items or []),
        "result": {k: v for k, v in (task.result or {}).items() if k != "problems"},
        "problems": (task.result or {}).get("problems") or [], "created_by": task.created_by,
        "created_at": when(task.created_at), "started_at": when(task.started_at), "finished_at": when(task.finished_at),
    }  # fmt: skip
