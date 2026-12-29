"""Putting approved products into Supabase, where Naqshkaar reads them.

For one product: the light file of the APPROVED model goes to `models/<category>/<handle>-<version>.glb`, the
store's main picture to `thumbnails/<category>/<handle>-<version>.webp`, and one row in `products` gets the
product's data and those two paths. The row follows contract/catalogue-product/v1: the app's own category names,
prices and sizes as decimal text. Columns the live table does not have yet are left out (docs/supabase/002).

Rules that keep Naqshkaar safe:
  * only approved models, fitted to the product's CURRENT size, are published;
  * a size estimated from the category is never published ("do not invent measurements"), nor is a product the
    scraper still has a question about, nor one whose category the app does not know;
  * the row is checked against the contract's schema, and the file is read by the app's own code first;
  * a row this dashboard did not create (e.g. entered by hand) is never overwritten;
  * files are uploaded first and removed again if the row cannot be written: no orphans;
  * a new version gets new file names, so no browser or CDN can serve a stale cached model;
  * nothing is ever deleted from the products table.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import yaml
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from naqshkaar_dashboard import images, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import Asset, ProductPicture, Publication
from naqshkaar_dashboard.services import app_check, pictures
from naqshkaar_dashboard.services.assets import _dims_changed, light_is_current
from naqshkaar_dashboard.services.jobs import category_slug, get_product, now_utc
from naqshkaar_dashboard.storage import Storage
from naqshkaar_dashboard.supabase import Supabase, SupabaseError


@dataclass
class PublishConfig:
    ignore_brands: set[str]
    thumbnail_max_px: int = 800


@lru_cache
def _load_schema(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def schema() -> dict[str, Any]:
    return _load_schema(str(get_settings().contract_dir / "schema.json"))


def app_categories() -> set[str]:
    return set(schema()["properties"]["category"]["enum"])


def contract_problems(row: dict[str, Any]) -> list[str]:
    """What in this row is not as the contract says (empty: nothing)."""
    validator = jsonschema.Draft202012Validator(schema())
    return [
        f"{'.'.join(map(str, e.absolute_path)) or 'row'}: {e.message[:200]}"
        for e in sorted(validator.iter_errors(row), key=lambda e: str(e.absolute_path))
    ]


@lru_cache
def _load_config(path: str, mtime: float) -> PublishConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return PublishConfig(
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


def file_sha256(asset: Asset) -> str | None:
    """The checksum of the light file, written by the check that made it."""
    return (asset.metrics or {}).get("web_sha256")


def is_current(ours: Publication | None, asset: Asset) -> bool:
    """The app has exactly this model. The same model turned, or fitted to a new size, is another file."""
    return ours is not None and ours.asset_id == asset.id and ours.model_sha256 == file_sha256(asset)


# What the scraper still wants a person to look at, in words. An unknown code blocks too, shown as it is.
REVIEW_REASONS = {
    "variant_picture_unknown": "It is not certain which picture shows this colour or size: choose it on the product's page.",
    "set_parts_missing": "A set whose parts have no sizes of their own.",
    "dimension_implausible": "The listed size cannot be right for this kind of product.",
    "dimension_name_mismatch": "The listed size does not match the product's name.",
    "dimension_axes_swapped": "Width, depth and height seem to be in another order on the store's page.",
    "dimension_looks_like_inches": "The size looks like inches written as centimetres.",
    "dimension_out_of_range": "The size is far from what is usual for this kind of product.",
    "dimension_conflict": "Two parts of the store's page give different sizes.",
    "dimension_axes_ambiguous": "It is not certain which side is the width and which the depth.",
    "dimension_unit_assumed_cm": "The page gives no unit; centimetres were assumed.",
    "dimension_unit_guessed_mm": "The page gives no unit; millimetres were guessed.",
    "dimension_unit_guessed_inches": "The page gives no unit; inches were guessed.",
    "dimension_range_value": "The page gives a range, not one size.",
    "multiple_dimension_sets": "The page gives several sizes; which one is this product's?",
    "dimensions_missing": "The page gives no size.",
    "dimension_from_category_default": "Part of the size is only typical for the category.",
    "category_conflict": "The product's name and its category disagree.",
    "unmapped_category": "The store's category is not known to us.",
    "multiple_prices_in_field": "The price field held several prices.",
    "dimension_one_module": "The size seems to be that of one module, not of the whole product.",
}
HARMLESS = {"missing_description"}


@dataclass(frozen=True)
class Issue:
    kind: str  # store | price | category | size | picture | review
    message: str


def product_issues(product: Any, category: str | None, its_pictures: list[ProductPicture]) -> list[Issue]:
    """Why the product itself cannot be published, whatever its model is like."""
    out: list[Issue] = []
    if not product["is_active"]:
        out.append(Issue("store", "The store no longer sells it."))
    if product["price"] is None or product["price"] <= 0:
        out.append(Issue("price", "No price."))
    if (product["currency"] or "PKR") != "PKR":
        out.append(Issue("price", "The price is not in PKR."))
    if category not in app_categories():
        out.append(Issue("category", f"Naqshkaar has no category for it ({category or 'none set'})."))
    if any(product[k] is None or product[k] <= 0 for k in ("width_cm", "depth_cm", "height_cm")):
        out.append(Issue("size", "The size is incomplete."))
    elif product["dimension_source"] == "category_default":
        out.append(Issue("size", "The size is only a typical size for the category: set the real one (set-dimensions)."))
    elif product["dimension_confidence"] not in ("high", "medium"):
        out.append(Issue("size", "The size is not certain: check it on the store's page and set it (set-dimensions)."))
    by_person = any(p.chosen and (p.chosen_by or p.accepted_by) for p in its_pictures)
    for code in product["review_reasons"] or []:
        name = code.split(":", 1)[0]
        if name in HARMLESS or (name == "variant_picture_unknown" and by_person):
            continue
        kind = ("picture" if name == "variant_picture_unknown"
                else "size" if "dimension" in name or name == "set_parts_missing" else "review")  # fmt: skip
        out.append(Issue(kind, REVIEW_REASONS.get(name, f"The scraper asks for a check: {code}.")))
    return out


def blockers(db: Session, storage: Storage, product_id: int) -> tuple[list[str], Asset | None, Any]:
    """Why this product cannot be published now (empty = it can), its approved model, the product."""
    product = get_product(db, product_id)
    if product is None:
        return ["The product does not exist."], None, None
    reasons: list[str] = []
    asset = approved_asset(db, product_id)
    if asset is None:
        reasons.append("No approved model yet.")
    elif asset.engine_code == "mock" and not _is_this_computer(get_settings().supabase_url):
        # The test engine builds a textured box. It must never reach Naqshkaar, whoever approved it.
        reasons.append(MOCK_REASON)
    elif _dims_changed(db, asset):
        reasons.append("The size changed after the model was approved: check the model again.")
    elif not asset.web_path or not storage.exists(asset.web_path):
        reasons.append("The model has no file for the app: press “Make the app version again”.")
    elif not light_is_current(asset):
        reasons.append("An older tool made the app version, and its colours may be wrong: press “Make the app version again”.")
    category = category_slug(db, product["category_id"])
    reasons += [i.message for i in product_issues(product, category, pictures.all_of(db, product_id))]
    why = product_photo(db, product_id)[2]
    if why:
        reasons.append(why)
    return reasons, asset, product


def product_photo(db: Session, product_id: int) -> tuple[ProductPicture | None, str | None, str | None]:
    """The photo the app shows: (our downloaded picture or None, its address, why there is none). What a person chose,
    else the store's main picture. An AI's picture is taken only when the product has no real one and a person accepted
    it."""
    person = _persons_picture(db, product_id)
    if person is not None and not person.ai_mark:
        return person, person.source_url, None
    c = scraper.product_images.c
    listed = db.execute(select(scraper.product_images).where(c.product_id == product_id).order_by(c.position)).all()
    if not any(i.is_primary for i in listed):
        return person, person.source_url if person else None, None if person else "No main picture for the thumbnail."
    ours = {p.source_url: p for p in pictures.all_of(db, product_id)}
    real = [i for i in listed if not i.ai_mark and not (i.source_url in ours and ours[i.source_url].ai_mark)]
    main = next((i for i in real if i.is_primary), None)
    if main is not None:
        return None, main.source_url, None
    chosen = pictures.chosen(db, product_id)
    best = next((i for i in real if chosen is not None and i.source_url == chosen.source_url), real[0] if real else None)
    if best is not None:
        picture = ours.get(best.source_url)
        return (picture if picture is not None and picture.stored_path else None), best.source_url, None
    accepted = next((p for p in ours.values() if p.ai_mark and "ai" in (p.confirmed or {}) and p.stored_path), None)
    if accepted is not None:
        return accepted, accepted.source_url, None
    return None, None, "An AI made all its pictures: accept one on the review page, or leave the product out."


def _persons_picture(db: Session, product_id: int) -> ProductPicture | None:
    """The picture a person chose. The scraper's main picture may show another colour."""
    picture = pictures.chosen(db, product_id)
    return picture if picture is not None and picture.chosen_by and picture.stored_path else None


MOCK_REASON = "The model was made by the mock test engine: generate it with a real engine."


def _is_this_computer(url: str) -> bool:
    """A stand-in Supabase on this machine, for a rehearsal of the whole flow."""
    return httpx.URL(url).host in ("127.0.0.1", "localhost") if url else False


def decimal_text(value: Decimal, places: str) -> str:
    return format(Decimal(str(value)).quantize(Decimal(places)), "f")


def build_row(product: Any, store_name: str, category: str | None, cfg: PublishConfig,
              model_path: str, thumbnail_path: str) -> dict[str, Any]:  # fmt: skip
    """Every field of contract v1. Prices and sizes are decimal text: a float cannot hold 1234.10 exactly."""
    brand = product["brand"]
    if brand and brand.casefold() in cfg.ignore_brands:
        brand = None
    checked = product["last_scraped_at"] or now_utc()
    return {
        "source_product_id": product["source_product_id"],
        "line_id": product["line_id"] or f"handle:{product['source_product_id']}",
        "variant_label": product["variant_label"],
        "name": product["title"][:200],
        "category": category,
        "type": None,
        "description": (product["description"] or "")[:5000] or None,
        "brand": brand,
        "retailer": store_name,
        "product_url": product["product_url"],
        "price": decimal_text(product["price"], "0.01"),
        "currency": product["currency"] or "PKR",
        "price_checked_at": checked.astimezone(UTC).isoformat(),
        "in_stock": product["in_stock"],
        "is_active": bool(product["is_active"]),
        "width": decimal_text(product["width_cm"], "0.1"),
        "depth": decimal_text(product["depth_cm"], "0.1"),
        "height": decimal_text(product["height_cm"], "0.1"),
        "dimension_unit": "cm",
        "dimension_source": product["dimension_source"],
        "dimension_confidence": product["dimension_confidence"],
        "color": (product["color"] or "")[:100] or None,
        "material": (product["material"] or "")[:100] or None,
        "components": product["components"],
        "model_path": model_path,
        "thumbnail_path": thumbnail_path,
        "model_format": "glb",
    }


# In the table since before the contract. The others are sent only once the owner has added the column.
OLD_COLUMNS = frozenset({
    "name", "category", "type", "description", "brand", "retailer", "product_url", "price", "currency",
    "price_checked_at", "width", "depth", "height", "dimension_unit", "color", "material", "model_path",
    "thumbnail_path", "model_format", "is_active",
})  # fmt: skip


def for_table(row: dict[str, Any], columns: set[str] | None) -> dict[str, Any]:
    """The part of a row the live table can hold. Without an `in_stock` column the app would offer a sold-out product,
    so until it exists such a product is switched off instead."""
    have = OLD_COLUMNS | (columns or set())
    out = {k: v for k, v in row.items() if k in have}
    if "in_stock" not in have and row.get("in_stock") is False:
        out["is_active"] = False
    return out


def context(db: Session, product: Any) -> tuple[str, str | None, str]:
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


def _same_row(sent: dict[str, Any], row: dict[str, Any]) -> bool:
    """Nothing but the time of the last price check differs (`publish-refresh` keeps that up to date)."""
    return {k: v for k, v in sent.items() if k != "price_checked_at"} == {
        k: v for k, v in row.items() if k != "price_checked_at"
    }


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
    replaces: str | None = None,
) -> Result:
    """`replaces`: the id of a row entered by hand (from the replace list) that this product takes over. Its link need
    not be the same text, and designs that use the row keep working."""
    reasons, asset, product = blockers(db, storage, product_id)
    rehearsal = dry_run and reasons == [MOCK_REASON]  # a dry run may show what a mock model's row would be
    if reasons and not rehearsal:
        return Result(product_id, "skipped", " ".join(reasons))
    assert asset is not None
    cfg = load_config()
    store_name, category, primary_url = context(db, product)
    folder = category
    ours = our_publication(db, product_id)
    name = f"{handle(product['source_product_id'])}-{asset.id.hex[:8]}"
    model_path = f"models/{folder}/{name}.glb"
    if ours is not None and ours.asset_id == asset.id and ours.model_path:
        # the same file keeps its address; another file gets a new one, or caches would serve the old model
        version = (file_sha256(asset) or "again")[:6]
        model_path = ours.model_path if is_current(ours, asset) else f"models/{folder}/{name}-{version}.glb"
    photo, photo_url, _ = product_photo(db, product_id)
    # another picture than the store's main one is another file: it gets another address
    version = photo.sha256 if photo else hashlib.sha256(photo_url.encode()).hexdigest() if photo_url != primary_url else ""
    picture_name = f"{name}-{version[:6]}" if version else name
    thumbnail_path = f"thumbnails/{folder}/{picture_name}.webp"
    row = build_row(product, store_name, category, cfg, model_path, thumbnail_path)
    wrong = contract_problems(row)
    if wrong:
        return Result(product_id, "skipped", "The row does not follow the contract: " + "; ".join(wrong), row)
    verdict = app_check.check(storage.path(asset.web_path), row["width"], row["depth"], row["height"])
    if not verdict.ok:
        return Result(product_id, "skipped", verdict.message, row, model_path, thumbnail_path)

    if rehearsal:
        return Result(product_id, "dry_run", "Rehearsal only. " + MOCK_REASON, row, model_path, thumbnail_path)
    if not supabase.configured:
        if dry_run:
            return Result(product_id, "dry_run", "Supabase is not configured; this is what would be written.",
                          for_table(row, None), model_path, thumbnail_path)  # fmt: skip
        return Result(product_id, "skipped", "Supabase is not configured (SUPABASE_URL / SUPABASE_SERVICE_KEY).")

    try:
        existing = supabase.find_by_product_url(product["product_url"])
        if replaces is not None:
            if ours is not None or (existing and str(existing["id"]) != replaces):
                return Result(product_id, "skipped", "This product already has another row in Supabase.", row)
            existing = supabase.find_by_id(replaces)
            if existing is None:
                return Result(product_id, "skipped", f"Supabase has no row {replaces}.", row)
            overwrite_manual = True
        row = for_table(row, set(existing or supabase.sample_row() or {}))
    except SupabaseError as exc:
        return _failed(db, product_id, asset, str(exc), row, by, dry_run)
    if existing and (ours is None or str(existing.get("id")) != ours.supabase_id) and not overwrite_manual:
        return Result(product_id, "skipped",
                      "Supabase already has a row for this product that this dashboard did not create "
                      "(probably entered by hand). It was not overwritten.", row)  # fmt: skip
    if existing and is_current(ours, asset) and _same_row(ours.payload, row):
        return Result(product_id, "skipped", "Already published, and nothing has changed.", row, model_path, thumbnail_path)
    if dry_run:
        action = "update its row" if existing else "add a new row"
        return Result(product_id, "dry_run", f"Would upload 2 files and {action}.", row, model_path, thumbnail_path)

    uploaded: list[str] = []
    try:
        if photo is not None and storage.exists(photo.stored_path):
            picture = storage.path(photo.stored_path).read_bytes()
        else:
            picture = images.fetch(photo_url, image_client, get_settings().max_input_image_mb * 1024 * 1024)
        thumbnail = images.to_webp(picture, cfg.thumbnail_max_px)
        supabase.upload(model_path, storage.path(asset.web_path).read_bytes(), "model/gltf-binary")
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
                       supabase_id=str(saved["id"]), model_path=model_path, model_sha256=file_sha256(asset), thumbnail_path=thumbnail_path,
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
    columns = set(supabase.sample_row() or {}) if product_ids else set()
    for product_id in product_ids:
        ours, product = our_publication(db, product_id), get_product(db, product_id)
        if ours is None or product is None:
            continue
        values = for_table(
            {
                "currency": product["currency"] or "PKR",
                "price_checked_at": (product["last_scraped_at"] or now_utc()).astimezone(UTC).isoformat(),
                "in_stock": product["in_stock"],
                # a product without a price cannot be offered: it is switched off and keeps its last price
                "is_active": bool(product["is_active"] and product["price"]),
            },
            columns,
        )
        if product["price"]:
            values["price"] = decimal_text(product["price"], "0.01")
        values["updated_at"] = now_utc().isoformat()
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
        if asset and is_current(ours, asset) and not reasons:
            state = "published"
        elif ours and not reasons:
            state = "update_ready"  # another approved model, or another file of it, than the one in Supabase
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
