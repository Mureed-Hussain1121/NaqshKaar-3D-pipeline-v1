"""Everything a person can do to products: change, add, copy, bring pictures and models, and do things to many at once
(scope: admin)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from naqshkaar_dashboard import serializers
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import require_admin, storage_dep
from naqshkaar_dashboard.models import MAX_CANDIDATES, ApiKey, ProductPicture
from naqshkaar_dashboard.services import (
    bulk,
    edits,
    history,
    jobs,
    pictures,
    questions,
    tasks,
    uploads,
)
from naqshkaar_dashboard.services.jobs import JobError
from naqshkaar_dashboard.storage import Storage

router = APIRouter(prefix="/api", tags=["products"], dependencies=[Depends(require_admin)])


class Changes(BaseModel):
    version: int | None = None  # of the product as the person saw it
    changes: dict[str, Any] = {}
    reset: list[str] = []


class Accepted(BaseModel):
    version: int | None = None
    reason: str = Field(min_length=1, max_length=300)


class Order(BaseModel):
    picture_ids: list[int] = Field(min_length=1, max_length=100)


class Mark(BaseModel):
    mark: str | None = Field(default=None, pattern="^(main|side|not_this)$")


class Many(BaseModel):
    product_ids: list[int] = Field(min_length=1, max_length=bulk.MOST)
    action: str
    category: str | None = None
    engine: str | None = None
    quality: str | None = None
    candidates: int | None = Field(default=None, ge=1, le=MAX_CANDIDATES)
    sure: bool = False  # for deleting from the app


def refuse(exc: JobError) -> HTTPException:
    field = getattr(exc, "field", None)
    return HTTPException(exc.status, {"message": str(exc), "field": field} if field else str(exc))


def read_upload(file: UploadFile, most_mb: int) -> bytes:
    data = file.file.read(most_mb * 1024 * 1024 + 1)
    if len(data) > most_mb * 1024 * 1024:
        raise HTTPException(413, f"The file is larger than {most_mb} MB")
    return data


# ------------------------------------------------------------------------------ one product


@router.post("/products", status_code=status.HTTP_201_CREATED)
def add_product(body: dict[str, Any], db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        product_id = edits.add(db, body, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return {"id": product_id}


@router.patch("/products/{product_id}")
def change_product(product_id: int, body: Changes, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        edits.save(db, product_id, body.changes, key.name, version=body.version, reset=body.reset)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return edits.shown(db, product_id)


@router.post("/products/{product_id}/copy", status_code=status.HTTP_201_CREATED)
def copy_product(product_id: int, body: dict[str, Any], db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        new = edits.copy(db, product_id, body, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return {"id": new}


@router.post("/products/{product_id}/accept-reason")
def accept_reason(product_id: int, body: Accepted, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        edits.accept_reason(db, product_id, body.reason, key.name, version=body.version)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return edits.shown(db, product_id)


@router.get("/products/{product_id}/history")
def product_history(product_id: int, db: Session = Depends(get_db)):
    return {"items": history.read(db, product_id=product_id, limit=200)}


# ------------------------------------------------------------------------------ its pictures


def _pictures(db: Session, product_id: int) -> list[dict[str, Any]]:
    rows = pictures.all_of(db, product_id)
    asked = questions.of(db, rows)
    return [serializers.picture(p, asked[p.id]) for p in rows]


@router.post("/products/{product_id}/pictures", status_code=status.HTTP_201_CREATED)
def upload_picture(
    product_id: int, file: UploadFile = File(...), db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep), key: ApiKey = Depends(require_admin),
):  # fmt: skip
    """One picture. The page sends several one after another, so each says for itself what is wrong with it."""
    data = read_upload(file, get_settings().max_input_image_mb)
    try:
        picture = uploads.add_picture(db, storage, product_id, data, file.filename, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return serializers.picture(picture, questions.of(db, [picture])[picture.id])


@router.post("/products/{product_id}/pictures/fetch", status_code=status.HTTP_201_CREATED)
def fetch_pictures(product_id: int, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    product = jobs.get_product(db, product_id)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such product")
    task = tasks.add(db, "fetch_pictures", f"Fetch the pictures of “{product['title']}”", {"product_id": product_id}, key.name,
                     key=f"fetch {product_id}")  # fmt: skip
    db.commit()
    return tasks.as_json(task)


@router.post("/products/{product_id}/pictures/order")
def order_pictures(product_id: int, body: Order, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    try:
        pictures.set_order(db, product_id, body.picture_ids, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return _pictures(db, product_id)


@router.post("/pictures/{picture_id}/mark")
def mark_picture(picture_id: int, body: Mark, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    picture = db.get(ProductPicture, picture_id)
    if picture is None or picture.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such picture")
    try:
        pictures.mark(db, picture, body.mark, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return _pictures(db, picture.product_id)


@router.post("/pictures/{picture_id}/cut-out", status_code=status.HTTP_201_CREATED)
def cut_out(picture_id: int, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    picture = db.get(ProductPicture, picture_id)
    if picture is None or picture.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such picture")
    task = tasks.add(db, "cut_out", "Remove the background of a picture", {"picture_ids": [picture_id]}, key.name,
                     key=f"cut {picture_id}")  # fmt: skip
    db.commit()
    return tasks.as_json(task)


@router.post("/products/{product_id}/model", status_code=status.HTTP_201_CREATED)
def upload_model(
    product_id: int, file: UploadFile = File(...), db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep), key: ApiKey = Depends(require_admin),
):  # fmt: skip
    data = read_upload(file, get_settings().max_mesh_upload_mb)
    try:
        asset = uploads.add_model(db, storage, product_id, data, file.filename, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return serializers.asset(asset)


# ------------------------------------------------------------------------------ many at once


@router.post("/products/bulk")
def many(body: Many, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    """What takes a while answers with its task; the rest is done at once."""
    ids = list(dict.fromkeys(body.product_ids))
    try:
        if body.action in bulk.LIVE_WORDS:
            if body.action == "delete" and not body.sure:
                raise JobError("Deleting from the app has to be confirmed", 409)
            answer = {"task": tasks.as_json(bulk.ask_live(db, ids, body.action, key.name))}
        elif body.action == "make":
            engine = body.engine or get_settings().default_engine
            answer = {"task": tasks.as_json(bulk.ask_models(db, ids, engine, body.candidates, body.quality, key.name))}
        elif body.action == "category":
            for product_id in ids:
                edits.save(db, product_id, {"category": body.category}, key.name, version=None)
            answer = {"changed": len(ids)}
        elif body.action in ("list_on", "list_off"):
            answer = {"changed": edits.working_list(db, ids, body.action == "list_on", key.name)}
        else:
            raise JobError(f"Unknown action “{body.action}”")
    except JobError as exc:
        db.rollback()
        raise refuse(exc) from exc
    db.commit()
    return answer
