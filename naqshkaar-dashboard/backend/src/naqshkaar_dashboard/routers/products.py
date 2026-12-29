"""Everything a person can do to products: change, add, copy, bring pictures and models, and do things to many at once
(scope: admin)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from naqshkaar_dashboard import machine, read_sizes, serializers
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import require_admin, storage_dep
from naqshkaar_dashboard.models import MAX_CANDIDATES, ApiKey, Asset, ProductPicture
from naqshkaar_dashboard.services import (
    bulk,
    edits,
    history,
    jobs,
    pictures,
    pieces,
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


class PieceOf(BaseModel):
    piece: str | None = Field(default=None, max_length=100)  # its key; None: the main piece, or the whole set
    cut_out: bool = False


class PieceModel(BaseModel):
    piece: str = Field(max_length=100)
    asset_id: uuid.UUID


Share = Annotated[float, Field(gt=0, lt=1)]


class Cuts(BaseModel):
    """Upright cuts as shares of the model: across its width from the left, across its depth from the back."""

    x: list[Share] = Field(default=[], max_length=6)
    z: list[Share] = Field(default=[], max_length=6)
    names: list[list[str | None]] = Field(min_length=1, max_length=7)
    turn: Literal[0, 90, 180, 270] = 0  # of the view the cuts were made in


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


# ------------------------------------------------------------------------------ the pieces of a set


@router.get("/products/{product_id}/set")
def the_set(product_id: int, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    """Every piece with its models and the ways to one, and where the app will put them."""
    try:
        return pieces.shown(db, storage, product_id)
    except JobError as exc:
        raise refuse(exc) from exc


@router.post("/pictures/{picture_id}/piece")
def picture_piece(picture_id: int, body: PieceOf, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
                  key: ApiKey = Depends(require_admin)):  # fmt: skip
    """`cut_out`: the same photo once more, for this piece alone. Otherwise: the picture shows only this piece."""
    picture = db.get(ProductPicture, picture_id)
    if picture is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such picture")
    try:
        if body.cut_out:
            picture = pieces.from_the_sets_photo(db, storage, picture, body.piece or "", key.name)
        else:
            pieces.give_picture(db, picture, body.piece, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return serializers.picture(picture, questions.of(db, [picture])[picture.id])


@router.post("/products/{product_id}/set/model", status_code=status.HTTP_201_CREATED)
def piece_model(product_id: int, body: PieceModel, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
                key: ApiKey = Depends(require_admin)):  # fmt: skip
    try:
        asset = pieces.use_model(db, storage, product_id, body.piece, body.asset_id, key.name)
    except JobError as exc:
        raise refuse(exc) from exc
    db.commit()
    return serializers.asset(asset)


@router.get("/assets/{asset_id}/split")
def split_view(asset_id: uuid.UUID, turn: int | None = Query(default=None, ge=0, le=270, multiple_of=90), db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such model")
    try:
        with machine.HEAVY:
            return pieces.split_view(db, storage, asset, turn)
    except JobError as exc:
        raise refuse(exc) from exc


@router.post("/assets/{asset_id}/split", status_code=status.HTTP_201_CREATED)
def split_model(asset_id: uuid.UUID, body: Cuts, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
                key: ApiKey = Depends(require_admin)):  # fmt: skip
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such model")
    try:
        with machine.HEAVY:
            made = pieces.cut(db, storage, asset, body.x, body.z, body.names, key.name, turn=body.turn)
    except JobError as exc:
        db.rollback()
        raise refuse(exc) from exc
    db.commit()
    return {"items": [serializers.asset(a) for a in made]}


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
    product_id: int, file: UploadFile = File(...), piece: str | None = Query(default=None, max_length=100), db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep), key: ApiKey = Depends(require_admin),
):  # fmt: skip
    """One picture. The page sends several one after another, so each says for itself what is wrong with it."""
    data = read_upload(file, get_settings().max_input_image_mb)
    try:
        picture = uploads.add_picture(db, storage, product_id, data, file.filename, key.name, piece=piece)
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


@router.get("/pictures/{picture_id}/sizes")
def sizes_in_picture(picture_id: int, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    """The numbers drawn in the picture. Which is which is said by the person who looks at it; nothing is changed here."""
    picture = db.get(ProductPicture, picture_id)
    if picture is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such picture")
    try:
        img = pictures.original(storage, picture)
        with machine.HEAVY:
            found = read_sizes.read(img)
    except JobError as exc:
        raise refuse(exc) from exc
    except read_sizes.NotInstalled as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"found": read_sizes.as_json(found), "width_px": img.width, "height_px": img.height}


@router.post("/pictures/{picture_id}/cut-out", status_code=status.HTTP_201_CREATED)
def cut_out(picture_id: int, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    picture = db.get(ProductPicture, picture_id)
    if picture is None or picture.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such picture")
    if picture.origin == "set":
        raise HTTPException(409, "It shows the whole set. Say where this piece is: “Click the object”, or draw a box around it")
    task = tasks.add(db, "cut_out", "Remove the background of a picture", {"picture_ids": [picture_id]}, key.name,
                     key=f"cut {picture_id}")  # fmt: skip
    db.commit()
    return tasks.as_json(task)


@router.post("/products/{product_id}/model", status_code=status.HTTP_201_CREATED)
def upload_model(
    product_id: int, file: UploadFile = File(...), piece: str | None = Query(default=None, max_length=100), db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep), key: ApiKey = Depends(require_admin),
):  # fmt: skip
    data = read_upload(file, get_settings().max_mesh_upload_mb)
    try:
        asset = uploads.add_model(db, storage, product_id, data, file.filename, key.name, piece=piece)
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
