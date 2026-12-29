"""The first page, the bin, the history and the settings (scope: admin)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import require_admin, storage_dep, supabase_dep
from naqshkaar_dashboard.models import ApiKey
from naqshkaar_dashboard.routers.products import refuse
from naqshkaar_dashboard.services import bin, bulk, history, home, options, tasks, upkeep
from naqshkaar_dashboard.services.jobs import JobError, now_utc
from naqshkaar_dashboard.storage import Storage
from naqshkaar_dashboard.supabase import Supabase

router = APIRouter(prefix="/api", tags=["office"], dependencies=[Depends(require_admin)])


@router.get("/home")
def first_page(db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    return home.overview(db, storage)


@router.get("/history")
def whole_history(limit: int = Query(default=100, ge=1, le=500), before: int | None = None, db: Session = Depends(get_db)):
    return {"items": history.read(db, limit=limit, before_id=before)}


@router.post("/continue", status_code=status.HTTP_201_CREATED)
def go_on(db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    """Every step that needs no person, for the products on the working list."""
    task = tasks.add(db, "continue", "Go on with everything that needs no person", {}, key.name, key="continue")
    db.commit()
    return tasks.as_json(task)


# ------------------------------------------------------------------------------ the bin


class Thing(BaseModel):
    kind: str
    ref: str = Field(max_length=60)
    take_off: bool = False  # it is live: take it off the app first


@router.get("/bin")
def in_the_bin(db: Session = Depends(get_db)):
    return {"days": bin.DAYS, "items": bin.listing(db)}


@router.post("/bin")
def to_the_bin(body: Thing, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
               supabase: Supabase = Depends(supabase_dep), key: ApiKey = Depends(require_admin)):  # fmt: skip
    try:
        row = bin._find(db, body.kind, body.ref)
        if bin.live(db, body.kind, row) is not None:
            if not body.take_off:
                raise JobError("It is in the app now. Take it off the app and put it in the bin?", 409)
            done = bulk.live_action(db, storage, supabase, None, row.product_id, "delete", by=key.name)
            if done.status != "published":
                raise JobError(f"It is still in the app: {done.message}", 409)
        bin.put(db, body.kind, body.ref, key.name)
    except JobError as exc:
        db.rollback()
        raise refuse(exc) from exc
    db.commit()
    return {"in_the_bin": True}


@router.post("/bin/back")
def put_back(body: Thing, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        bin.back(db, body.kind, body.ref, key.name)
    except JobError as exc:
        db.rollback()
        raise refuse(exc) from exc
    db.commit()
    return {"in_the_bin": False}


@router.post("/bin/for-good")
def for_good(body: Thing, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
             key: ApiKey = Depends(require_admin)):  # fmt: skip
    try:
        files = bin.for_good(db, storage, body.kind, body.ref, key.name)
    except JobError as exc:
        db.rollback()
        raise refuse(exc) from exc
    db.commit()
    return {"files": files}


# ------------------------------------------------------------------------------ settings


class NewKey(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scope: str


class Value(BaseModel):
    value: Any


class Groups(BaseModel):
    codes: list[str] = Field(min_length=1, max_length=10)


@router.get("/settings")
def settings(db: Session = Depends(get_db)):
    return options.everything(db)


@router.put("/settings/{name}")
def change_setting(name: str, body: Value, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        value = options.put(db, name, body.value, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return {"value": value}


@router.get("/keys")
def keys(db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    rows = db.scalars(select(ApiKey).order_by(ApiKey.revoked_at.is_not(None), ApiKey.id)).all()
    when = lambda v: v.isoformat() if v else None  # noqa: E731
    return {"items": [
        {"id": k.id, "name": k.name, "scope": k.scope, "prefix": k.prefix, "created_at": when(k.created_at),
         "last_used_at": when(k.last_used_at), "revoked_at": when(k.revoked_at), "this_one": k.id == key.id}
        for k in rows
    ]}  # fmt: skip


@router.post("/keys", status_code=status.HTTP_201_CREATED)
def make_key(body: NewKey, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        row, secret = upkeep.make_key(db, body.name, body.scope, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return {"id": row.id, "name": row.name, "scope": row.scope, "key": secret}


@router.post("/keys/{key_id}/revoke")
def revoke_key(key_id: int, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    row = db.get(ApiKey, key_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such key")
    if row.id == key.id:
        raise HTTPException(409, "This is the key you are signed in with. Sign in with another one first.")
    if row.revoked_at is None:
        row.revoked_at = now_utc()
        history.note(db, key.name, "key_revoked", ref=row.id, title=row.name)
    db.commit()
    return {"revoked": True}


@router.get("/storage")
def storage_use(db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    groups = [{k: v for k, v in g.items() if k != "paths"} | {"some": g["paths"][:20]} for g in upkeep.can_go(db, storage)]
    return {"kinds": upkeep.storage_report(storage), "can_go": groups}


@router.post("/storage/free")
def free_up(body: Groups, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
            key: ApiKey = Depends(require_admin)):  # fmt: skip
    return upkeep.free(db, storage, body.codes, key.name)


@router.get("/backups")
def backups(db: Session = Depends(get_db)):
    folder = upkeep.backup_folder(db)
    return {"folder": str(folder), "items": upkeep.backups(folder)}


@router.post("/backups", status_code=status.HTTP_201_CREATED)
def back_up(db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    task = tasks.add(db, "backup", "Back up the catalogue", {}, key.name, key="backup")
    db.commit()
    return tasks.as_json(task)


@router.get("/health/all")
def health(db: Session = Depends(get_db), storage: Storage = Depends(storage_dep), supabase: Supabase = Depends(supabase_dep)):
    return {"items": upkeep.health(db, storage, supabase)}
