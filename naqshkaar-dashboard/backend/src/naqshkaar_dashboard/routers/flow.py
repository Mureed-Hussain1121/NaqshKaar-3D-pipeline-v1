"""The Flow and Review pages: every product's stage, its pictures and cut-outs, and the models to look at (scope: admin)."""

from __future__ import annotations

import io
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout, flat, machine, segment, serializers
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_db, get_engine
from naqshkaar_dashboard.deps import require_admin, storage_dep
from naqshkaar_dashboard.models import MAX_CANDIDATES, ApiKey, Asset, ProductPicture
from naqshkaar_dashboard.services import (
    assets,
    catalogue,
    dress,
    flow,
    history,
    jobs,
    make,
    pictures,
    pieces,
    questions,
)
from naqshkaar_dashboard.storage import Storage

router = APIRouter(prefix="/api", tags=["flow"], dependencies=[Depends(require_admin)])


class Corners(BaseModel):
    corners: list[tuple[float, float]] = Field(min_length=4, max_length=4)


Part = Annotated[float, Field(ge=0, le=1)]


class Pointed(BaseModel):
    """Where a person clicked: (x, y, does it belong to the product), from 0 to 1; and a box around it."""

    points: list[tuple[Part, Part, bool]] = Field(default=[], max_length=40)
    box: tuple[Part, Part, Part, Part] | None = None


class Regenerate(BaseModel):
    engine: str | None = None
    picture_id: int | None = None
    piece: str | None = Field(default=None, max_length=100)  # of a set: from the picture chosen for that piece
    candidates: int | None = Field(default=None, ge=1, le=MAX_CANDIDATES)
    params: dict[str, Any] = {}
    priority: int = Field(default=10, ge=-100, le=100)  # before the rest: someone is waiting for it


class Accept(BaseModel):
    set_answer: str | None = None  # for a set: main_part | whole_set (services/questions.py)


class Selection(BaseModel):
    product_ids: list[int] = Field(max_length=2000)


def _refuse(exc: jobs.JobError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def _picture(db: Session, picture_id: int) -> ProductPicture:
    picture = db.get(ProductPicture, picture_id)
    if picture is None or picture.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such picture")
    return picture


@router.get("/flow")
def overview(all_products: bool = Query(default=False, alias="all"), db: Session = Depends(get_db)):
    return flow.overview(db, all_products=all_products)


@router.put("/flow/selection")
def select_products(body: Selection, db: Session = Depends(get_db)):
    try:
        count = flow.select_products(db, body.product_ids)
    except jobs.JobError as exc:
        raise _refuse(exc) from exc
    db.commit()
    return {"selected": count}


@router.post("/flow/continue")
def go_on(db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    """The automatic steps that need neither the store nor the cut-out model. The rest: `naqshkaar-dashboard run`."""
    ids = flow.selected(db) or flow.everything(db)
    db.commit()
    return flow.run(get_engine(), storage, None, None, ids, engine_code=get_settings().default_engine).__dict__


# ------------------------------------------------------------------------------ pictures


def _shown(db: Session, picture: ProductPicture) -> dict[str, Any]:
    db.flush()
    return serializers.picture(picture, questions.of(db, [picture])[picture.id])


@router.get("/products/{product_id}/pictures")
def product_pictures(product_id: int, db: Session = Depends(get_db)):
    if jobs.get_product(db, product_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such product")
    rows = pictures.all_of(db, product_id)
    asked = questions.of(db, rows)
    return [serializers.picture(p, asked[p.id]) for p in rows]


@router.get("/pictures/{picture_id}/{which}")
def picture_file(
    picture_id: int, which: str, px: int | None = Query(default=None, ge=32, le=1600, description="at most this large, for a list"),
    db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
):  # fmt: skip
    picture = _picture(db, picture_id)
    paths = {"original": picture.stored_path, "cutout": picture.cutout_path, "mask": picture.mask_path}
    path = paths.get(which)
    if not path or not storage.exists(path):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not there yet")
    if px is not None:  # the originals have up to 60 megapixels
        with Image.open(storage.path(path)) as img:
            img.draft("RGB", (px * 2, px * 2))
            small = ImageOps.exif_transpose(img)
            small.thumbnail((px, px))
            buffer = io.BytesIO()
            small.convert("RGBA" if which == "cutout" else "RGB").save(buffer, "WEBP", quality=82, method=2)
        return Response(buffer.getvalue(), media_type="image/webp", headers={"Cache-Control": "private, max-age=86400"})
    # The name of the file is its content's checksum, so a browser may keep it; nosniff: it is the store's file.
    kind = "image/png"
    if which == "original":
        with Image.open(storage.path(path)) as img:
            kind = Image.MIME.get(img.format or "", "application/octet-stream")
    return FileResponse(storage.path(path), media_type=kind,
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache"})  # fmt: skip


@router.post("/pictures/{picture_id}/choose")
def choose(picture_id: int, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    picture = _picture(db, picture_id)
    try:
        pictures.choose(db, picture, key.name)
        history.note(db, key.name, "picture_chosen", product_id=picture.product_id, ref=picture.id)
    except jobs.JobError as exc:
        raise _refuse(exc) from exc
    db.commit()
    return _shown(db, picture)


@router.post("/pictures/{picture_id}/accept")
def accept(
    picture_id: int, body: Accept | None = None, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)
):
    """A person looked at the picture and its cut-out: they are good, and the open questions are answered with yes."""
    picture = _picture(db, picture_id)
    try:
        pictures.accept(db, picture, key.name, set_answer=body.set_answer if body else None)
        history.note(db, key.name, "picture_accepted", product_id=picture.product_id, ref=picture.id)
    except jobs.JobError as exc:
        raise _refuse(exc) from exc
    db.commit()
    return _shown(db, picture)


@router.put("/pictures/{picture_id}/mask")
def save_mask(
    picture_id: int,
    file: UploadFile = File(..., description="PNG with the picture's shape; only its transparency is used"),
    base: str | None = Query(default=None, max_length=80, description="the outline it was made from (`mask_version`)"),
    db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep),
    key: ApiKey = Depends(require_admin),
):
    picture = _picture(db, picture_id)
    limit = get_settings().max_input_image_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, "The mask is too large")
    try:
        if base is not None and picture.mask_path and base != serializers.mask_version(picture):
            who = (picture.cutout_meta or {}).get("edited_by") or "the dashboard"
            raise jobs.JobError(f"Changed by {who} {history.ago(picture.updated_at)}. Load it again, then change it.", 409)
        pictures.save_mask(db, storage, picture, data, key.name)
        history.note(db, key.name, "mask_saved", product_id=picture.product_id, ref=picture.id)
    except jobs.JobError as exc:
        raise _refuse(exc) from exc
    db.commit()
    return _shown(db, picture)


@router.post("/pictures/{picture_id}/outline")
def outline(picture_id: int, body: Pointed, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    """The outline of what a person points at, as a grey PNG. Nothing is saved: the page shows it, and saves the mask when
    the person is happy with it."""
    picture = _picture(db, picture_id)
    try:
        img = pictures.original(storage, picture)
        mask = segment.outline(picture.stored_path, img, body.points, body.box)
    except segment.NotInstalled as exc:
        raise HTTPException(409, str(exc)) from exc
    except jobs.JobError as exc:
        raise _refuse(exc) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(cutout.png(mask), media_type="image/png")


@router.put("/pictures/{picture_id}/corners")
def set_corners(
    picture_id: int, body: Corners, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)
):
    """Where the corners of a rug, mirror or picture are in the photo (0..1, from the top left, clockwise)."""
    picture = _picture(db, picture_id)
    try:
        corners = flat.check_corners([list(c) for c in body.corners])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    picture.cutout_meta = {**(picture.cutout_meta or {}), "corners": [list(c) for c in corners]}
    picture.accepted_by = key.name
    db.commit()
    return _shown(db, picture)


# ------------------------------------------------------------------------------ models


@router.post("/products/{product_id}/regenerate", status_code=status.HTTP_201_CREATED)
def regenerate(
    product_id: int,
    body: Regenerate | None = None,
    db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep),
    key: ApiKey = Depends(require_admin),
):
    """A new try from the chosen (or given) picture. A rug, mirror or picture is built here at once."""
    wanted = body or Regenerate()
    if jobs.get_product(db, product_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such product")
    picture = _picture(db, wanted.picture_id) if wanted.picture_id else pictures.chosen(db, product_id, wanted.piece)
    if picture is None or picture.product_id != product_id:
        raise HTTPException(409, "Choose a picture of this product first")
    try:
        made = make.ask(
            db, storage, product_id=product_id, picture_ids=[picture.id], engine_code=wanted.engine or get_settings().default_engine,
            candidates=wanted.candidates, params=wanted.params, priority=wanted.priority, by=key.name,
        )  # fmt: skip
    except jobs.JobError as exc:
        raise _refuse(exc) from exc
    db.commit()
    return made.as_json()


# ------------------------------------------------------------------------------ a made bed


class Bedding(BaseModel):
    colour: str = Field(default="white", max_length=20)
    pillows: int = Field(default=2, ge=0, le=4)
    add_mattress: bool = False
    mattress: dict[str, float] | None = None  # left, right, back, front, top; None: found by itself


def _bed(db: Session, asset_id: uuid.UUID) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such model")
    return asset


@router.get("/assets/{asset_id}/bedding")
def bedding(asset_id: uuid.UUID, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    try:
        return dress.info(db, storage, _bed(db, asset_id))
    except jobs.JobError as exc:
        raise _refuse(exc) from exc


@router.post("/assets/{asset_id}/bedding/preview")
def bedding_preview(asset_id: uuid.UUID, body: Bedding, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    """The bedding alone, as a GLB. Nothing is kept."""
    try:
        look = dress.look_of(body.colour, body.pillows, body.add_mattress)
        data = dress.preview(db, storage, _bed(db, asset_id), look, body.mattress)
    except jobs.JobError as exc:
        raise _refuse(exc) from exc
    return Response(data, media_type="model/gltf-binary", headers={"Cache-Control": "no-store"})


@router.put("/assets/{asset_id}/bedding")
def set_bedding(asset_id: uuid.UUID, body: Bedding | None = None, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
                key: ApiKey = Depends(require_admin)):  # fmt: skip
    """Into the app's file, or (no body) out of it."""
    asset = _bed(db, asset_id)
    try:
        look = dress.look_of(body.colour, body.pillows, body.add_mattress) if body else None
        with machine.HEAVY:
            dress.save(db, storage, asset, look, body.mattress if body else None, key.name)
        history.note(db, key.name, "model_dressed", product_id=asset.product_id, ref=asset.id,
                     after={"colour": body.colour, "pillows": body.pillows, "add_mattress": body.add_mattress} if body else None)  # fmt: skip
    except jobs.JobError as exc:
        db.rollback()
        raise _refuse(exc) from exc
    db.commit()
    return serializers.asset(asset)


@router.get("/review")
def to_review(all_products: bool = Query(default=False, alias="all"), db: Session = Depends(get_db)):
    """Everything the Review page needs, in one answer: products whose next step is a person's look at a model or a
    cut-out, with their pictures and the candidates of the latest try."""
    chosen = flow.selected(db)
    ids = flow.everything(db) if all_products or not chosen else chosen
    items = []
    for f in flow.load(db, ids):
        step = flow.decide(f)
        if step.who != "person" or step.stage in ("scraped", "reviewed"):
            continue
        items.append({**_review_item(db, f), "step": {"stage": step.stage, "action": step.action, "blocker": step.blocker}})
    items += [_piece_item(db, product_id, piece) for product_id, piece in pieces.to_review(db, ids)]
    items.sort(key=lambda i: i["step"]["stage"] != "generated")  # finished models first, then pictures
    return {"items": items, "reject_reasons": assets.REJECT_REASONS}


@router.get("/review/{product_id}")
def review_one(product_id: int, piece: str | None = Query(default=None, max_length=100), db: Session = Depends(get_db)):
    if piece is not None:
        if jobs.get_product(db, product_id, piece) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "This set has no such piece")
        return {"items": [_piece_item(db, product_id, piece)], "reject_reasons": assets.REJECT_REASONS}
    found = flow.load(db, [product_id])
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such product")
    step = flow.decide(found[0])
    return {
        "items": [{**_review_item(db, found[0]), "step": {"stage": step.stage, "action": step.action, "blocker": step.blocker}}],
        "reject_reasons": assets.REJECT_REASONS,
    }


def _piece_item(db: Session, product_id: int, piece: str) -> dict[str, Any]:
    """One piece of a set, reviewed like a product: its own size, pictures and notes."""
    whole, part = catalogue.get_product(db, product_id), jobs.get_product(db, product_id, piece) or {}
    photos = db.scalars(select(ProductPicture).where(ProductPicture.product_id == product_id, ProductPicture.piece == piece)).all()
    asked = questions.of(db, photos)
    found = db.scalars(select(Asset).where(Asset.product_id == product_id, Asset.piece == piece).order_by(Asset.created_at.desc())).all()
    latest = [a for a in found if a.status == "in_review"] or found[:1]
    size = {k: float(part[f"{k}_cm"]) if part.get(f"{k}_cm") is not None else None for k in ("width", "depth", "height")}
    category = jobs.category_slug(db, part.get("category_id"))
    kept = {k: whole[k] for k in ("id", "store", "price", "currency", "color", "material", "product_url")}
    return {
        "product": {**kept, "title": part.get("title") or whole["title"], "category": {"slug": category, "name": category}, "review_reasons": [],
                    "dimensions": {**whole["dimensions"], "width_cm": size["width"], "depth_cm": size["depth"], "height_cm": size["height"]}},
        "piece": piece, "is_flat": category in flat.FLAT, "is_set": False,
        "pictures": [serializers.picture(p, asked[p.id]) for p in pictures.in_order(photos, asked)],
        "candidates": [serializers.asset(a) for a in sorted(latest, key=flow.candidate_order)],
        "step": {"stage": "generated", "action": "Review it", "blocker": None},
    }  # fmt: skip


def _review_item(db: Session, f: flow.Facts) -> dict[str, Any]:
    newest = max((a.created_at for a in f.assets), default=None)
    latest = [a for a in f.assets if a.created_at == newest]
    if latest and latest[0].job_id:
        latest = [a for a in f.assets if a.job_id == latest[0].job_id]
    # a model of an earlier try that still waits for a person must be here: nowhere else can it be approved
    latest += [a for a in f.assets if a.status == "in_review" and a not in latest]
    product = catalogue.get_product(db, f.product["id"])
    return {
        "product": {k: product[k] for k in ("id", "title", "store", "category", "price", "currency", "dimensions",
                                            "color", "material", "product_url", "review_reasons")},
        "piece": None,
        "is_flat": f.category in flat.FLAT,
        "is_set": f.category in cutout.SETS or questions.count_pieces(f.product) > 1,
        "pictures": [serializers.picture(p, f.questions[p.id]) for p in f.pictures],
        "candidates": [serializers.asset(a) for a in sorted(latest, key=flow.candidate_order)],
    }  # fmt: skip


@router.get("/assets/{asset_id}/photo-picture")
def photo_picture(asset_id: uuid.UUID, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    """The photo and the model from the photo's angle, side by side (and the model with corrected paint)."""
    asset = db.get(Asset, asset_id)
    if asset is None or not asset.photo_match or not storage.exists(assets.photo_picture(asset)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This model was not compared with a photo")
    return FileResponse(storage.path(assets.photo_picture(asset)), media_type="image/webp")


@router.get("/assets/{asset_id}/web-file")
def web_file(asset_id: uuid.UUID, bare: bool = False, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)):
    """The light file: exactly what the app will load. `bare`: without the bedding a person put on it."""
    asset = db.get(Asset, asset_id)
    if asset is None or asset.deleted_at is not None or not asset.web_path or not storage.exists(asset.web_path):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no light file for this model")
    path = dress.bare_path(asset) if bare and storage.exists(dress.bare_path(asset)) else asset.web_path
    return FileResponse(storage.path(path), media_type="model/gltf-binary", filename=f"{asset.id}.glb")
