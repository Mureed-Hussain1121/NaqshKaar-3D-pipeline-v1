"""Reviewing models (approve, reject, turn, check again) and publishing to Supabase (scope: admin)."""

from __future__ import annotations

import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from naqshkaar_dashboard import serializers
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import image_client, require_admin, storage_dep, supabase_dep
from naqshkaar_dashboard.models import ApiKey, Asset
from naqshkaar_dashboard.services import assets, bulk, edits, history, publish, tasks
from naqshkaar_dashboard.services.jobs import JobError, get_product, product_of
from naqshkaar_dashboard.storage import Storage
from naqshkaar_dashboard.supabase import Supabase

router = APIRouter(prefix="/api", tags=["models"])


class Review(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    reason: str | None = Field(default=None, max_length=40)  # assets.REJECT_REASONS
    stretch_ok: bool = False  # the reviewer compared both shapes
    front_ok: bool = False  # the reviewer saw its front at the front label
    notes_ok: bool = False  # the reviewer read the notes: approve anyway
    product_ok: bool = False  # made from an AI's picture, and it is exactly this product
    note: str | None = Field(default=None, max_length=2000)


class Turn(BaseModel):
    degrees: int


class Paint(BaseModel):
    use: bool  # false: back to the paint as it was generated


class Live(BaseModel):
    action: str = Field(pattern="^(publish|again|refresh|hide|show|delete)$")
    dry_run: bool = False
    name: str | None = Field(default=None, max_length=300)  # typed by the person, to delete it from the app


class Again(BaseModel):
    asset_ids: list[uuid.UUID] | None = Field(default=None, max_length=2000)  # None: every one that is out of date


class PublishOptions(BaseModel):
    dry_run: bool = False
    overwrite_manual: bool = False
    replaces: str | None = Field(default=None, max_length=64)  # a row entered by hand, from the replace list


def _asset(db: Session, asset_id: uuid.UUID) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None or asset.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such model")
    return asset


def _note(db: Session, asset: Asset, who: str, what: str, **more) -> None:
    product = product_of(db, asset) or get_product(db, asset.product_id)
    history.note(db, who, what, product_id=asset.product_id, ref=asset.id, title=product["title"] if product else None, **more)


def _run(db: Session, fn) -> None:
    try:
        fn()
    except JobError as exc:
        db.commit()  # keep a state change made on the way (e.g. stale)
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()


@router.get("/assets/{asset_id}")
def get_asset(asset_id: uuid.UUID, db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    return serializers.asset(_asset(db, asset_id))


@router.post("/assets/{asset_id}/review")
def review(asset_id: uuid.UUID, body: Review, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    asset = _asset(db, asset_id)
    if asset.status in ("approved", "rejected") and asset.reviewed_by and asset.reviewed_by != key.name and body.decision == "approve":
        raise HTTPException(409, f"{asset.status.capitalize()} by {asset.reviewed_by} {history.ago(asset.reviewed_at)}")

    def decide() -> None:
        assets.review(
            db, asset, body.decision, body.note, key.name, reason=body.reason, stretch_ok=body.stretch_ok,
            front_ok=body.front_ok, notes_ok=body.notes_ok, product_ok=body.product_ok,
        )  # fmt: skip
        after = {"notes": [n["code"] for n in assets.notes(asset)]} if body.decision == "approve" else {"reason": body.reason, "note": body.note}
        _note(db, asset, key.name, "model_approved" if body.decision == "approve" else "model_rejected", after=after)

    _run(db, decide)
    return serializers.asset(asset)


@router.post("/assets/{asset_id}/turn")
def turn(asset_id: uuid.UUID, body: Turn, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    asset = _asset(db, asset_id)
    _run(db, lambda: (assets.turn(asset, body.degrees), _note(db, asset, key.name, "model_turned", after=body.degrees)))
    return serializers.asset(asset)


@router.post("/assets/{asset_id}/paint")
def paint(asset_id: uuid.UUID, body: Paint, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    asset = _asset(db, asset_id)
    _run(db, lambda: (assets.use_paint(asset, body.use, key.name), _note(db, asset, key.name, "model_painted", after=body.use)))
    return serializers.asset(asset)


@router.post("/assets/{asset_id}/check-again")
def check_again(asset_id: uuid.UUID, db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    asset = _asset(db, asset_id)
    _run(db, lambda: assets.check_again(asset))
    return serializers.asset(asset)


@router.post("/assets/remake-light", status_code=status.HTTP_201_CREATED)
def remake_light(body: Again, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    """The file for the app again, for these models or for all that are out of date. Needs no GPU."""
    try:
        task = bulk.ask_light(db, None if body.asset_ids is None else [str(i) for i in body.asset_ids], key.name)
    except JobError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return {"task": tasks.as_json(task) if task else None}


@router.post("/products/{product_id}/live")
def live(
    product_id: int, body: Live, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
    supabase: Supabase = Depends(supabase_dep), client: httpx.Client = Depends(image_client), key: ApiKey = Depends(require_admin),
):  # fmt: skip
    """One thing done to one product in the app, or what it would do (`dry_run`)."""
    try:
        if body.action == "delete" and not body.dry_run:
            product = get_product(db, product_id)
            if product is None or " ".join((body.name or "").split()).casefold() != " ".join(product["title"].split()).casefold():
                raise JobError("Type the product's name to delete it from the app", 409)
        result = bulk.live_action(db, storage, supabase, client, product_id, body.action, by=key.name, dry_run=body.dry_run)
    except JobError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from exc
    db.commit()
    return result.__dict__


@router.get("/products/{product_id}/app-view")
def app_view(
    product_id: int, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
    supabase: Supabase = Depends(supabase_dep), client: httpx.Client = Depends(image_client), _: ApiKey = Depends(require_admin),
):  # fmt: skip
    """What the app gets: the row, the picture and the model, and what differs from what is live."""
    standing = publish.standing(db, storage, product_id)
    if standing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such product")
    try:
        would = publish.publish_product(db, storage, supabase, client, product_id, by="", dry_run=True, again=True)
    finally:
        db.rollback()
    photo, url, _why = publish.product_photo(db, product_id)
    ours = publish.our_publication(db, product_id)
    return {
        **standing, "row": would.row, "message": would.message, "live_row": ours.payload if ours else None,
        "picture_url": f"/api/pictures/{photo.id}/original" if photo is not None and photo.stored_path else url,
        "buy_link": edits.buy_link(db, get_product(db, product_id)),
        "model_version": publish.version_of_the_file(db, standing["asset_id"]),
    }  # fmt: skip


@router.get("/publish")
def publish_overview(
    db: Session = Depends(get_db), storage: Storage = Depends(storage_dep),
    supabase: Supabase = Depends(supabase_dep), _: ApiKey = Depends(require_admin),
):  # fmt: skip
    return {
        "configured": supabase.configured,
        "url": get_settings().supabase_url or None,
        "bucket": get_settings().supabase_bucket,
        "items": publish.overview(db, storage),
    }


@router.post("/products/{product_id}/publish")
def publish_product(
    product_id: int,
    body: PublishOptions | None = None,
    db: Session = Depends(get_db),
    storage: Storage = Depends(storage_dep),
    supabase: Supabase = Depends(supabase_dep),
    client: httpx.Client = Depends(image_client),
    key: ApiKey = Depends(require_admin),
):
    options = body or PublishOptions()
    result = publish.publish_product(
        db, storage, supabase, client, product_id, by=key.name,
        dry_run=options.dry_run, overwrite_manual=options.overwrite_manual,
        replaces=options.replaces,
    )  # fmt: skip
    db.commit()
    return result.__dict__


@router.post("/publish/refresh")
def refresh(
    db: Session = Depends(get_db), supabase: Supabase = Depends(supabase_dep), key: ApiKey = Depends(require_admin)
):
    if not supabase.configured:
        raise HTTPException(409, "Supabase is not configured (SUPABASE_URL / SUPABASE_SERVICE_KEY in backend/.env)")
    counts = publish.refresh_published(db, supabase, key.name)
    db.commit()
    return counts
