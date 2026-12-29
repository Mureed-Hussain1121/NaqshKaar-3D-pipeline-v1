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
from naqshkaar_dashboard.services import assets, publish
from naqshkaar_dashboard.services.jobs import JobError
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


class PublishOptions(BaseModel):
    dry_run: bool = False
    overwrite_manual: bool = False
    replaces: str | None = Field(default=None, max_length=64)  # a row entered by hand, from the replace list


def _asset(db: Session, asset_id: uuid.UUID) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such model")
    return asset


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
    _run(db, lambda: assets.review(
        db, asset, body.decision, body.note, key.name, reason=body.reason, stretch_ok=body.stretch_ok,
        front_ok=body.front_ok, notes_ok=body.notes_ok, product_ok=body.product_ok,
    ))
    return serializers.asset(asset)


@router.post("/assets/{asset_id}/turn")
def turn(asset_id: uuid.UUID, body: Turn, db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    asset = _asset(db, asset_id)
    _run(db, lambda: assets.turn(asset, body.degrees))
    return serializers.asset(asset)


@router.post("/assets/{asset_id}/paint")
def paint(asset_id: uuid.UUID, body: Paint, db: Session = Depends(get_db), key: ApiKey = Depends(require_admin)):
    asset = _asset(db, asset_id)
    _run(db, lambda: assets.use_paint(asset, body.use, key.name))
    return serializers.asset(asset)


@router.post("/assets/{asset_id}/check-again")
def check_again(asset_id: uuid.UUID, db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    asset = _asset(db, asset_id)
    _run(db, lambda: assets.check_again(asset))
    return serializers.asset(asset)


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
    db: Session = Depends(get_db), supabase: Supabase = Depends(supabase_dep), _: ApiKey = Depends(require_admin)
):
    if not supabase.configured:
        raise HTTPException(409, "Supabase is not configured (SUPABASE_URL / SUPABASE_SERVICE_KEY in backend/.env)")
    counts = publish.refresh_published(db, supabase)
    db.commit()
    return counts
