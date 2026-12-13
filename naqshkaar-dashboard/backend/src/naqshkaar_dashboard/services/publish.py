"""Putting approved products into Supabase, where Naqshkaar reads them.

For one product: the APPROVED model (already fitted to the real size) goes to
`models/<category>/<handle>-<version>.glb`, the store's main picture to
`thumbnails/<category>/<handle>-<version>.webp`, and one row in `products` gets the product's data
and those two paths, in exactly the columns Naqshkaar already reads (its handover document).

Rules that keep Naqshkaar safe:
  * only approved models, fitted to the product's CURRENT size, are published;
  * a size estimated from the category is never published ("do not invent measurements");
  * a row this dashboard did not create (e.g. entered by hand) is never overwritten;
  * files are uploaded first and removed again if the row cannot be written: no orphans;
  * a new version gets new file names, so no browser or CDN can serve a stale cached model;
  * nothing is ever deleted from the products table.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from naqshkaar_dashboard import images, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import Asset, Publication
from naqshkaar_dashboard.services.assets import _dims_changed
from naqshkaar_dashboard.services.jobs import get_product, now_utc
from naqshkaar_dashboard.storage import Storage
from naqshkaar_dashboard.supabase import Supabase, SupabaseError


@dataclass
class PublishConfig:
    categories: dict[str, str]
    ignore_brands: set[str]
    thumbnail_max_px: int = 800

    def category_for(self, slug: str | None) -> str:
        return self.categories.get(slug or "", "other")


@lru_cache
def _load_config(path: str, mtime: float) -> PublishConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return PublishConfig(
        categories={str(k): str(v) for k, v in (data.get("categories") or {}).items()},
        ignore_brands={str(b).casefold() for b in data.get("ignore_brands") or []},
        thumbnail_max_px=int(data.get("thumbnail_max_px", 800)),
    )


def load_config() -> PublishConfig:
    path = get_settings().publish_config
    return _load_config(str(path), path.stat().st_mtime)


@dataclass
class Result:
    product_id: int
    status: str  # published | skipped | failed | dry_run
    message: str
    row: dict[str, Any] = field(default_factory=dict)
    model_path: str | None = None
    thumbnail_path: str | None = None


def handle(source_product_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", source_product_id.casefold()).strip("-")
    return slug or "product"


def approved_asset(db: Session, product_id: int) -> Asset | None:
    return db.scalar(
        select(Asset)
        .where(Asset.product_id == product_id, Asset.status == "approved")
        .order_by(Asset.reviewed_at.desc().nulls_last(), Asset.created_at.desc())
        .limit(1)
    )


def our_publication(db: Session, product_id: int) -> Publication | None:
    """The latest successful publication: proof of which Supabase row this dashboard owns."""
    return db.scalar(
        select(Publication)
        .where(Publication.product_id == product_id, Publication.status == "published")
        .order_by(Publication.created_at.desc())
        .limit(1)
    )


def blockers(db: Session, storage: Storage, product_id: int) -> tuple[list[str], Asset | None, Any]:
    """Why this product cannot be published now (empty = it can), its approved model, the product."""
    product = get_product(db, product_id)
    if product is None:
        return ["The product does not exist."], None, None
    reasons: list[str] = []
    asset = approved_asset(db, product_id)
    if asset is None:
        reasons.append("No approved model yet.")
    elif asset.engine_code == "mock":
        # The test engine builds a textured box. It must never reach Naqshkaar, whoever approved it.
        reasons.append("The model was made by the mock test engine: generate it with a real engine.")
    elif _dims_changed(db, asset):
        reasons.append("The size changed after the model was approved: check the model again.")
    elif not asset.fit_path or not storage.exists(asset.fit_path):
        reasons.append("The fitted model file is missing: check the model again.")
    if not product["is_active"]:
        reasons.append("The store no longer sells it.")
    if any(product[k] is None for k in ("width_cm", "depth_cm", "height_cm")):
        reasons.append("The size is incomplete.")
    elif product["dimension_source"] == "category_default":
        reasons.append("The size is only a typical size for the category: set the real one (set-dimensions).")
    if product["price"] is None:
        reasons.append("No price.")
    primary = db.execute(
        select(scraper.product_images.c.source_url).where(
            scraper.product_images.c.product_id == product_id, scraper.product_images.c.is_primary
        )
    ).scalar()
    if not primary:
        reasons.append("No main picture for the thumbnail.")
    return reasons, asset, product


def build_row(product: Any, store_name: str, category_slug: str | None, cfg: PublishConfig,
              model_path: str, thumbnail_path: str) -> dict[str, Any]:  # fmt: skip
    """The Supabase row: exactly the columns of Naqshkaar's handover document."""
    brand = product["brand"]
    if brand and brand.casefold() in cfg.ignore_brands:
        brand = None
    row = {
        "name": product["title"],
        "category": cfg.category_for(category_slug),
        "type": category_slug,
        "description": product["description"],
        "brand": brand,
        "retailer": store_name,
        "product_url": product["product_url"],
        "price": float(product["price"]),
        "currency": product["currency"] or "PKR",
        "price_checked_at": (product["last_scraped_at"] or now_utc()).isoformat(),
        "width": float(product["width_cm"]),
        "depth": float(product["depth_cm"]),
        "height": float(product["height_cm"]),
        "dimension_unit": "cm",
        "color": product["color"],
        "material": product["material"],
        "model_path": model_path,
        "thumbnail_path": thumbnail_path,
        "model_format": "glb",
        "is_active": bool(product["is_active"]),
    }
    if get_settings().supabase_extra_columns:
        row["source_product_id"] = product["source_product_id"]
        row["dimension_source"] = product["dimension_source"]
        row["dimension_confidence"] = product["dimension_confidence"]
    return row


def _context(db: Session, product: Any) -> tuple[str, str | None, str]:
    store = db.execute(select(scraper.stores.c.name).where(scraper.stores.c.id == product["store_id"])).scalar()
    category = db.execute(
        select(scraper.categories.c.slug).where(scraper.categories.c.id == product["category_id"])
    ).scalar()
    primary = db.execute(
        select(scraper.product_images.c.source_url).where(
            scraper.product_images.c.product_id == product["id"], scraper.product_images.c.is_primary
        )
    ).scalar()
    return store or "", category, primary


def publish_product(
    db: Session,
    storage: Storage,
    supabase: Supabase,
    image_client: httpx.Client,
    product_id: int,
    *,
    by: str,
    dry_run: bool = False,
    overwrite_manual: bool = False,
) -> Result:
    reasons, asset, product = blockers(db, storage, product_id)
    if reasons:
        return Result(product_id, "skipped", " ".join(reasons))
    assert asset is not None
    cfg = load_config()
    store_name, category_slug, primary_url = _context(db, product)
    folder = cfg.category_for(category_slug)
    name = f"{handle(product['source_product_id'])}-{asset.id.hex[:8]}"
    model_path, thumbnail_path = f"models/{folder}/{name}.glb", f"thumbnails/{folder}/{name}.webp"
    row = build_row(product, store_name, category_slug, cfg, model_path, thumbnail_path)

    if not supabase.configured:
        if dry_run:
            return Result(product_id, "dry_run", "Supabase is not configured; this is what would be written.",
                          row, model_path, thumbnail_path)  # fmt: skip
        return Result(product_id, "skipped", "Supabase is not configured (SUPABASE_URL / SUPABASE_SERVICE_KEY).")

    ours = our_publication(db, product_id)
    try:
        existing = supabase.find_by_product_url(product["product_url"])
    except SupabaseError as exc:
        return _failed(db, product_id, asset, str(exc), row, by, dry_run)
    if existing and (ours is None or str(existing.get("id")) != ours.supabase_id) and not overwrite_manual:
        return Result(product_id, "skipped",
                      "Supabase already has a row for this product that this dashboard did not create "
                      "(probably entered by hand). It was not overwritten.", row)  # fmt: skip
    if dry_run:
        action = "update its row" if existing else "add a new row"
        return Result(product_id, "dry_run", f"Would upload 2 files and {action}.", row, model_path, thumbnail_path)

    uploaded: list[str] = []
    try:
        picture = images.fetch(primary_url, image_client, get_settings().max_input_image_mb * 1024 * 1024)
        thumbnail = images.to_webp(picture, cfg.thumbnail_max_px)
        supabase.upload(model_path, storage.path(asset.fit_path).read_bytes(), "model/gltf-binary")
        uploaded.append(model_path)
        supabase.upload(thumbnail_path, thumbnail, "image/webp")
        uploaded.append(thumbnail_path)
        # updated_at is sent on insert too: the live table fills it by default today, but publishing
        # should not depend on a default someone could change.
        stamp = {"updated_at": now_utc().isoformat()}
        if existing:
            saved = supabase.update(str(existing["id"]), {**row, **stamp})
        else:
            saved = supabase.insert({**row, **stamp})
    except (SupabaseError, images.ImageFetchError) as exc:
        try:
            supabase.delete(uploaded)  # no orphans in Storage
        except SupabaseError:
            pass
        return _failed(db, product_id, asset, str(exc), row, by, dry_run)

    previous = [p for p in ((existing or {}).get("model_path"), (existing or {}).get("thumbnail_path")) if p]
    stale_files = [p for p in previous if p not in (model_path, thumbnail_path)] if ours else []
    try:
        supabase.delete(stale_files)  # the previous version's files, only if they were ours
    except SupabaseError:
        pass
    db.add(Publication(product_id=product_id, asset_id=asset.id, status="published",
                       supabase_id=str(saved["id"]), model_path=model_path, thumbnail_path=thumbnail_path,
                       payload=row, published_by=by))  # fmt: skip
    db.execute(
        update(scraper.products)
        .where(scraper.products.c.id == product_id)
        .values(model3d_url=supabase.public_url(model_path))
    )
    db.flush()
    return Result(product_id, "published", "Published." if not existing else "Updated.", row, model_path, thumbnail_path)


def _failed(db: Session, product_id: int, asset: Asset, error: str, row: dict, by: str, dry_run: bool) -> Result:
    if not dry_run:
        db.add(Publication(product_id=product_id, asset_id=asset.id, status="failed", error=error[:2000],
                           payload=row, published_by=by))  # fmt: skip
        db.flush()
    return Result(product_id, "failed", error, row)


def refresh_published(db: Session, supabase: Supabase) -> dict[str, int]:
    """Bring price, stock and 'still sold' of every published product up to date in Supabase.
    No files are uploaded; a product the store dropped becomes is_active = false (never deleted)."""
    counts = {"updated": 0, "failed": 0}
    product_ids = db.scalars(select(Publication.product_id).where(Publication.status == "published").distinct()).all()
    for product_id in product_ids:
        ours, product = our_publication(db, product_id), get_product(db, product_id)
        if ours is None or product is None:
            continue
        values = {
            "price": float(product["price"]) if product["price"] is not None else None,
            "currency": product["currency"] or "PKR",
            "price_checked_at": (product["last_scraped_at"] or now_utc()).isoformat(),
            "is_active": bool(product["is_active"]),
            "updated_at": now_utc().isoformat(),
        }
        try:
            supabase.update(ours.supabase_id, values)
            counts["updated"] += 1
        except SupabaseError:
            counts["failed"] += 1
    return counts


def overview(db: Session, storage: Storage) -> list[dict[str, Any]]:
    """Every product that has an approved model or was published, with what it needs."""
    ids = set(db.scalars(select(Asset.product_id).where(Asset.status == "approved")).all())
    ids |= set(db.scalars(select(Publication.product_id)).all())
    out = []
    for product_id in sorted(ids):
        reasons, asset, product = blockers(db, storage, product_id)
        if product is None:
            continue
        ours = our_publication(db, product_id)
        last_failed = db.scalar(
            select(Publication).where(Publication.product_id == product_id)
            .order_by(Publication.created_at.desc()).limit(1)
        )  # fmt: skip
        if ours and asset and ours.asset_id == asset.id and not reasons:
            state = "published"
        elif ours and not reasons:
            state = "update_ready"  # a newer approved model than the one in Supabase
        elif ours:
            state = "published_blocked"
        else:
            state = "blocked" if reasons else "ready"
        out.append({
            "product_id": product_id,
            "title": product["title"],
            "state": state,
            "reasons": reasons,
            "asset_id": str(asset.id) if asset else None,
            "published_at": ours.created_at.isoformat() if ours else None,
            "model_path": ours.model_path if ours else None,
            "last_error": last_failed.error if last_failed and last_failed.status == "failed" else None,
        })  # fmt: skip
    return out
