"""The scraped catalogue for the web UI: products, categories, headline numbers, model files."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import serializers
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import require_admin, storage_dep
from naqshkaar_dashboard.models import Asset, GenerationEngine, GenerationJob
from naqshkaar_dashboard.services import catalogue, edits, jobs
from naqshkaar_dashboard.storage import Storage

router = APIRouter(prefix="/api", tags=["catalogue"], dependencies=[Depends(require_admin)])


@router.get("/products")
def list_products(
    db: Session = Depends(get_db),
    search: str | None = Query(default=None, max_length=200),
    category: str | None = None,
    status_3d: str | None = None,
    needs_review: bool | None = None,
    include_inactive: bool = False,
    store: str | None = Query(default=None, max_length=50),
    live: str | None = None,
    held: str | None = None,
    own: bool = False,
    selected: bool = False,
    sort: str = "title",
    descending: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    if sort not in catalogue.SORTS:
        raise HTTPException(422, f"sort must be one of: {', '.join(catalogue.SORTS)}")
    if status_3d is not None and status_3d not in catalogue.STATUSES_3D:
        raise HTTPException(422, f"status_3d must be one of: {', '.join(catalogue.STATUSES_3D)}")
    if live is not None and live not in catalogue.LIVE:
        raise HTTPException(422, f"live must be one of: {', '.join(catalogue.LIVE)}")
    if held is not None and held not in catalogue.HELD:
        raise HTTPException(422, f"held must be one of: {', '.join(catalogue.HELD)}")
    total, items = catalogue.list_products(
        db,
        search=search,
        category=category,
        status_3d=status_3d,
        needs_review=needs_review,
        include_inactive=include_inactive,
        store=store,
        live=live,
        held=held,
        own=own,
        selected=selected,
        sort=sort,
        descending=descending,
        limit=limit,
        offset=offset,
    )
    return {"total": total, "items": items}


@router.get("/products/{product_id}")
def get_product(product_id: int, db: Session = Depends(get_db)):
    product = catalogue.get_product(db, product_id)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such product")
    product_jobs = db.scalars(
        select(GenerationJob)
        .where(GenerationJob.product_id == product_id)
        .order_by(GenerationJob.created_at.desc())
    ).all()
    product["jobs"] = [serializers.job(j) for j in product_jobs]
    product["assets"] = [
        serializers.asset(a)
        for a in db.scalars(
            select(Asset).where(Asset.product_id == product_id).order_by(Asset.created_at.desc())
        )
    ]
    product["edits"] = edits.shown(db, product_id)
    return product


@router.get("/filters")
def list_filters(db: Session = Depends(get_db)):
    return catalogue.filters(db)


@router.get("/categories")
def list_categories(db: Session = Depends(get_db)):
    return catalogue.leaf_categories(db)


@router.get("/stats")
def get_stats(db: Session = Depends(get_db)):
    online = jobs.online_workers(db)
    engines = db.scalars(select(GenerationEngine).where(GenerationEngine.is_enabled)).all()
    return {
        "catalogue": catalogue.stats(db),
        "workers_online": [serializers.worker(w, True) for w in online],
        "engines_online": sorted(
            e.code for e in engines if any(e.code in (w.engines or []) for w in online)
        ),
    }


@router.get("/assets/{asset_id}/file")
def asset_file(
    asset_id: uuid.UUID, db: Session = Depends(get_db), storage: Storage = Depends(storage_dep)
):
    asset = db.get(Asset, asset_id)
    if asset is None or asset.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such model")
    path = storage.path(asset.fit_path or asset.glb_path)
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The model file is missing from DATA_DIR")
    return FileResponse(path, media_type="model/gltf-binary", filename=f"{asset.id}.glb")
