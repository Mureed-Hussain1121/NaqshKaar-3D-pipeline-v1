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
  * files are uploaded first, then the row is written: until that moment the old version stays live. What was uploaded
    is written down before the upload starts, so whatever breaks, the next try takes away what no row uses;
  * a new version gets new file names, so no browser or CDN can serve a stale cached model;
  * a row is deleted only when a person asks for it by name. The app keeps its own copy for saved designs and only
    stops offering the product (backend/app/ingestion/supabase/sync.py in the app).

Every change of Supabase goes through one function, `write`, which can also only say what it would do.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import yaml
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session

from naqshkaar_dashboard import images, parts, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import Asset, ProductEdit, ProductPicture, Publication
from naqshkaar_dashboard.services import app_check, history, pictures
from naqshkaar_dashboard.services.assets import (
    _dims_changed,
    light_is_current,
    may_stand_backwards,
    shown_as_a_box,
)
from naqshkaar_dashboard.services.jobs import JobError, category_slug, get_product, now_utc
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


def approved_asset(db: Session, product_id: int, piece: str | None = None) -> Asset | None:
    """The one approved last: of the product, or of one piece of the set."""
    return db.scalar(
        select(Asset)
        .where(Asset.product_id == product_id, Asset.piece.is_not_distinct_from(piece), Asset.status == "approved")
        .order_by(Asset.reviewed_at.desc().nulls_last(), Asset.created_at.desc())
        .limit(1)
    )


def our_publication(db: Session, product_id: int) -> Publication | None:
    """The latest thing done to the product's row that worked: proof of which Supabase row this dashboard owns. None
    when there is none, or when it was deleted from the app."""
    latest = db.scalar(
        select(Publication)
        .where(Publication.product_id == product_id, Publication.status == "published")
        .order_by(Publication.id.desc())
        .limit(1)
    )
    return latest if latest is not None and latest.action != "delete" else None


def is_hidden(db: Session, product_id: int) -> bool:
    """A person hid it. A price update in between does not show it again."""
    return db.scalar(
        select(Publication.action)
        .where(Publication.product_id == product_id, Publication.status == "published", Publication.action != "refresh")
        .order_by(Publication.id.desc())
        .limit(1)
    ) == "hide"


def version_of_the_file(db: Session, asset_id: str | None) -> str | None:
    """Changes whenever the app's file of this model does: a page that adds it to the address never shows an old one."""
    asset = db.get(Asset, uuid.UUID(asset_id)) if asset_id else None
    return (file_sha256(asset) or "")[:12] or None if asset is not None else None


def file_sha256(asset: Asset) -> str | None:
    """The checksum of the light file, written by the check that made it."""
    return (asset.metrics or {}).get("web_sha256")


def piece_models(db: Session, storage: Storage, product: Any) -> tuple[dict[str, Asset], dict[str, str]]:
    """The approved model of every piece beside the main one, and why a piece goes without one: the app draws a labelled
    box for it then. A piece never stops its set."""
    found: dict[str, Asset] = {}
    without: dict[str, str] = {}
    for key, part in parts.others(product["components"]).items():
        asset, name = approved_asset(db, product["id"], key), str(part.get("name") or key)
        if asset is None:
            without[key] = f"{name}: no approved model."
        elif asset.engine_code == "mock" and not _is_this_computer(get_settings().supabase_url):
            without[key] = f"{name}: only a test model."
        elif _dims_changed(db, asset):
            without[key] = f"{name}: its size changed after the model was approved: check it again."
        elif not asset.web_path or not storage.exists(asset.web_path) or not light_is_current(asset):
            without[key] = f"{name}: its app version has to be made again."
        else:
            found[key] = asset
    return found, without


def piece_path(product: Any, category: str, key: str, asset: Asset) -> str:
    """A piece's file is named after its model and its content: another file always has another address."""
    version = (file_sha256(asset) or "x")[:6]
    return f"models/{category}/{handle(product['source_product_id'])}-{parts.slug(key)}-{asset.id.hex[:8]}-{version}.glb"


def with_models(product: Any, paths: dict[str, str]) -> list[dict[str, Any]] | None:
    """The set's pieces as the contract writes them. What only the dashboard needs to know stays here."""
    if not parts.is_set(product):
        return product["components"] or None
    out = []
    for key, part in parts.keyed(product["components"]):
        clean = {k: part[k] for k in ("name", "category", "quantity", *parts.SIZE) if part.get(k) is not None}
        out.append({**clean, "model_path": paths[key]} if key in paths else clean)
    return out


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
    "dimension_size_not_named": "Several sizes are sold, and the page does not say which one this is.",
    "dimension_without_mirror": "The dresser is sold with its mirror, and the height is the dresser's alone.",
    "dimension_part_taller": "The page says that the back is higher than the whole.",
    "change_held": "The store changed it so much that it cannot be right: take the change over, or keep what we had.",
}
HARMLESS = {"missing_description"}


@dataclass(frozen=True)
class Issue:
    kind: str  # store | price | category | link | size | picture | review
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
    if not product["product_url"]:
        out.append(Issue("link", "It has no link to the store's page: add one on the product's page."))
    if any(product[k] is None or product[k] <= 0 for k in ("width_cm", "depth_cm", "height_cm")):
        out.append(Issue("size", "The size is incomplete."))
    elif product["dimension_source"] == "category_default":
        out.append(Issue("size", "The size is only a typical size for the category: set the real one (set-dimensions)."))
    elif product["dimension_confidence"] not in ("high", "medium"):
        out.append(Issue("size", "The size is not certain: check it on the store's page and set it (set-dimensions)."))
    for _, part in parts.keyed(product["components"]) if parts.is_set(product) else []:
        if parts.size_cm(part) is None:
            out.append(Issue("size", f"The piece “{part.get('name')}” has no size: set it on the product's page."))
    by_person = any(p.chosen and p.piece is None and (p.chosen_by or p.accepted_by) for p in its_pictures)
    for code in product["review_reasons"] or []:
        name = code.split(":", 1)[0]
        if name in HARMLESS or (name == "variant_picture_unknown" and by_person):
            continue
        if name == "set_parts_missing" and parts.is_set(product):  # a person wrote the pieces down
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
    if product["deleted_at"] is not None:
        return ["It is in the bin."], None, product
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
    reasons += [i.message for i in product_issues(product, category, _pictures(db, product_id))]
    why = product_photo(db, product_id)[2]
    if why:
        reasons.append(why)
    return reasons, asset, product


def _pictures(db: Session, product_id: int) -> list[ProductPicture]:
    """In the order a person put them in. Which is the best one is no question here, and answering it costs a look at
    every product."""
    return list(db.scalars(
        select(ProductPicture).where(ProductPicture.product_id == product_id).order_by(ProductPicture.position, ProductPicture.id)
    ))  # fmt: skip


def product_photo(db: Session, product_id: int) -> tuple[ProductPicture | None, str | None, str | None]:
    """The photo the app shows: (our downloaded picture or None, its address, why there is none). What a person chose,
    else the store's main picture. An AI's picture is taken only when the product has no real one and a person accepted
    it."""
    person = _persons_picture(db, product_id)
    if person is not None and not person.ai_mark:
        return person, person.source_url, None
    c = scraper.product_images.c
    refused = set(db.scalars(
        select(ProductPicture.source_url)
        .where(ProductPicture.product_id == product_id, or_(ProductPicture.mark == "not_this", ProductPicture.deleted_at.is_not(None)))
        .execution_options(include_deleted=True)
    ))  # fmt: skip
    on_page = db.execute(select(scraper.product_images).where(c.product_id == product_id).order_by(c.position)).all()
    listed = [i for i in on_page if i.source_url not in refused]
    brought = next((p for p in _pictures(db, product_id) if p.origin == "upload" and p.piece is None and p.stored_path and not p.ai_mark
                    and p.mark != "not_this"), None)  # fmt: skip
    if not listed and brought is not None:
        return brought, brought.source_url, None
    if not any(i.is_primary for i in on_page):
        return person, person.source_url if person else None, None if person else "No main picture for the thumbnail."
    ours = {p.source_url: p for p in _pictures(db, product_id)}
    real = [i for i in listed if not i.ai_mark
            and not (i.source_url in ours and (ours[i.source_url].ai_mark or ours[i.source_url].piece))]  # fmt: skip
    main = next((i for i in real if i.is_primary), None)
    if main is not None:
        return None, main.source_url, None
    chosen = pictures.chosen(db, product_id)
    best = next((i for i in real if chosen is not None and i.source_url == chosen.source_url), real[0] if real else None)
    if best is not None:
        picture = ours.get(best.source_url)
        return (picture if picture is not None and picture.stored_path else None), best.source_url, None
    accepted = next((p for p in ours.values() if p.piece is None and p.ai_mark and "ai" in (p.confirmed or {}) and p.stored_path), None)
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
              model_path: str, thumbnail_path: str, piece_paths: dict[str, str] | None = None) -> dict[str, Any]:  # fmt: skip
    """Every field of contract v1. Prices and sizes are decimal text: a float cannot hold 1234.10 exactly."""
    brand = product["brand"]
    if brand and brand.casefold() in cfg.ignore_brands:
        brand = None
    checked = product["price_checked_at"] or now_utc()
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
        "components": with_models(product, piece_paths or {}),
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
    category = db.execute(
        select(scraper.categories.c.slug).where(scraper.categories.c.id == product["category_id"])
    ).scalar()
    primary = db.execute(
        select(scraper.product_images.c.source_url).where(
            scraper.product_images.c.product_id == product["id"], scraper.product_images.c.is_primary
        )
    ).scalar()
    return product["retailer"] or "", category, primary


def differences(sent: dict[str, Any], row: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """What the app has, and what it would get, for each column that differs. The time of the last price check alone is
    no difference: `refresh` keeps that up to date."""
    return {
        k: (sent.get(k), v) for k, v in row.items()
        if k not in ("price_checked_at", "updated_at") and k in sent and sent.get(k) != v
    }  # fmt: skip


# ------------------------------------------------------------------------------ the one function that writes


@dataclass
class File:
    path: str
    content_type: str
    load: Callable[[], bytes]


@dataclass
class Change:
    """One change of one product in Supabase, worked out completely before anything is sent."""

    product_id: int
    action: str  # models.PUBLICATION_ACTIONS
    message: str  # what would happen, for a dry run
    done: str = "Done."
    row_id: str | None = None  # None: a new row
    values: dict[str, Any] = field(default_factory=dict)  # columns to write
    payload: dict[str, Any] = field(default_factory=dict)  # the whole row as the app has it afterwards
    files: list[File] = field(default_factory=list)
    old_files: list[str] = field(default_factory=list)  # ours, and not needed afterwards
    asset_id: Any = None
    model_path: str | None = None
    model_sha256: str | None = None
    thumbnail_path: str | None = None


def files_in(row: dict[str, Any] | None) -> set[str]:
    """Every file a row of the app points to."""
    row = row or {}
    parts = row.get("components") if isinstance(row.get("components"), list) else []
    paths = [row.get("model_path"), row.get("thumbnail_path"), *(p.get("model_path") for p in parts if isinstance(p, dict))]
    return {p for p in paths if p}


@contextmanager
def _one_at_a_time(db: Session) -> Iterator[None]:
    """One change of Supabase at a time, in the whole dashboard. A change that is uploading has files that no row uses yet:
    to the clean-up of another change they would look left behind. The lock is on a connection of its own, because a
    change commits several times."""
    with db.get_bind().connect() as own:
        own.execute(text("SELECT pg_advisory_lock(726004)"))
        try:
            yield
        finally:
            own.execute(text("SELECT pg_advisory_unlock(726004)"))


def write(db: Session, supabase: Supabase, change: Change, *, by: str, dry_run: bool = False) -> Result:
    """Do it: clean up after an earlier try, upload, write the row, take the old files away. Or only say it."""
    if dry_run:
        return Result(change.product_id, "dry_run", change.message, change.values, change.model_path, change.thumbnail_path)
    with _one_at_a_time(db):
        return _write(db, supabase, change, by)


def _write(db: Session, supabase: Supabase, change: Change, by: str) -> Result:
    result = Result(change.product_id, "dry_run", change.message, change.values, change.model_path, change.thumbnail_path)
    record = Publication(
        product_id=change.product_id, action=change.action, status="failed", error="It did not finish",
        asset_id=change.asset_id, supabase_id=change.row_id, model_path=change.model_path, model_sha256=change.model_sha256,
        thumbnail_path=change.thumbnail_path, payload=change.payload, published_by=by,
        # the new files and the old ones: which of them the row uses in the end, only the row can say (`clean_up`)
        leftovers=sorted({*(f.path for f in change.files), *change.old_files}),
    )  # fmt: skip
    try:
        tidy(db, supabase)
        db.add(record)
        db.commit()  # before the first byte is sent: whatever happens now, the next try knows what to look for
        for file in change.files:
            supabase.upload(file.path, file.load(), file.content_type)
        if change.action == "delete":
            supabase.delete_row(change.row_id)
        else:
            stamp = {"updated_at": now_utc().isoformat()}  # the live table's default is not relied on
            values = {**change.values, **stamp}
            saved = supabase.update(change.row_id, values) if change.row_id else supabase.insert(values)
            record.supabase_id = str(saved["id"])
    except (SupabaseError, images.ImageFetchError) as exc:
        if record not in db:
            db.add(record)
        record.error = str(exc)[:2000]
        db.commit()
        try:
            clean_up(db, supabase, change.product_id)  # often only the row was refused: no orphans then
        except SupabaseError:
            pass
        db.commit()
        return Result(change.product_id, "failed", str(exc), change.values)
    record.status, record.error = "published", None
    record.leftovers = [p for p in change.old_files if p not in files_in(change.payload)]
    db.flush()
    db.execute(
        update(scraper.products).where(scraper.products.c.id == change.product_id)
        .values(model3d_url=supabase.public_url(change.model_path) if change.model_path and change.action != "delete" else None)
    )  # fmt: skip
    history.note(db, by, {"publish": "published", "refresh": "refreshed", "hide": "hidden", "show": "shown",
                          "delete": "taken_off"}[change.action], product_id=change.product_id, ref=record.supabase_id,
                 title=change.payload.get("name"), after={"model_path": change.model_path})  # fmt: skip
    db.commit()
    try:
        clean_up(db, supabase, change.product_id)
        db.commit()
    except SupabaseError:
        db.rollback()  # the next change takes them away
    result.status, result.message = "published", change.done
    return result


def tidy(db: Session, supabase: Supabase) -> None:
    """Whatever earlier changes left behind, of any product."""
    waiting = select(Publication.product_id).where(func.jsonb_array_length(Publication.leftovers) > 0).distinct()
    for product_id in db.scalars(waiting).all():
        clean_up(db, supabase, product_id)


def clean_up(db: Session, supabase: Supabase, product_id: int) -> list[str]:
    """Delete files that a broken try left behind, or that an old version used. A file the product's row uses now is
    never touched: a write whose answer was lost may have worked."""
    records = [
        r for r in db.scalars(select(Publication).where(Publication.product_id == product_id).order_by(Publication.id))
        if r.leftovers
    ]  # fmt: skip
    if not records:
        return []
    used = files_in(_row_in_the_app(db, supabase, product_id))
    gone = sorted({p for r in records for p in r.leftovers} - used)
    supabase.delete(gone)
    for record in records:
        record.leftovers = []
    db.flush()
    return gone


def _row_in_the_app(db: Session, supabase: Supabase, product_id: int) -> dict[str, Any] | None:
    """This product's row as it is now, also when we were never told that writing it worked."""
    ours = our_publication(db, product_id)
    if ours is not None and ours.supabase_id:
        return supabase.find_by_id(ours.supabase_id)
    product = get_product(db, product_id)
    found = supabase.find_by_product_url(product["product_url"]) if product is not None and product["product_url"] else None
    if found is None:
        return None
    mine = {r.model_path for r in db.scalars(select(Publication).where(Publication.product_id == product_id)) if r.model_path}
    return found if found.get("model_path") in mine else None


# ------------------------------------------------------------------------------ what a person can ask for

NOT_CONFIGURED = "Supabase is not configured (SUPABASE_URL / SUPABASE_SERVICE_KEY)."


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
    again: bool = False,
) -> Result:
    """`replaces`: the id of a row entered by hand (from the replace list) that this product takes over. Its link need
    not be the same text, and designs that use the row keep working. `again`: also when nothing changed: new file
    addresses, and the row is written again."""
    reasons, asset, product = blockers(db, storage, product_id)
    rehearsal = dry_run and reasons == [MOCK_REASON]  # a dry run may show what a mock model's row would be
    if reasons and not rehearsal:
        return Result(product_id, "skipped", " ".join(reasons))
    assert asset is not None
    if not dry_run and is_hidden(db, product_id):
        return Result(product_id, "skipped", "It is hidden from the app. Show it again first, then publish the newer version.")
    ours = our_publication(db, product_id)
    row, files, photo_url = _row_and_files(db, storage, image_client, product, asset, ours, again)
    model_path, thumbnail_path = row["model_path"], row["thumbnail_path"]
    wrong = contract_problems(row)
    if wrong:
        return Result(product_id, "skipped", "The row does not follow the contract: " + "; ".join(wrong), row)
    verdict = app_check.check(storage.path(asset.web_path), row["width"], row["depth"], row["height"])
    as_a_box = shown_as_a_box(asset)
    if not verdict.ok and not (as_a_box and verdict.readable):
        return Result(product_id, "skipped", verdict.message, row, model_path, thumbnail_path)
    models, without = piece_models(db, storage, product)
    for key, part in parts.others(row["components"]).items():
        if key in models:
            verdict = app_check.check(storage.path(models[key].web_path), part["width"], part["depth"], part["height"])
            if not verdict.ok and not (shown_as_a_box(models[key]) and verdict.readable):
                return Result(product_id, "skipped", f"{part['name']}: {verdict.message}", row, model_path, thumbnail_path)

    if rehearsal:
        return Result(product_id, "dry_run", "Rehearsal only. " + MOCK_REASON, row, model_path, thumbnail_path)
    if not supabase.configured:
        if dry_run:
            return Result(product_id, "dry_run", "Supabase is not configured; this is what would be written.",
                          for_table(row, None), model_path, thumbnail_path)  # fmt: skip
        return Result(product_id, "skipped", NOT_CONFIGURED)

    try:
        existing = _row_in_the_app(db, supabase, product_id)
        mine = existing is not None
        if existing is None:
            existing = supabase.find_by_product_url(row["product_url"])
            if existing is not None and _belongs_to_another(db, existing, product_id):
                existing = None  # another colour with the same link: this one gets a row of its own
        if replaces is not None:
            if ours is not None or (existing and str(existing["id"]) != replaces):
                return Result(product_id, "skipped", "This product already has another row in Supabase.", row)
            existing = supabase.find_by_id(replaces)
            if existing is None:
                return Result(product_id, "skipped", f"Supabase has no row {replaces}.", row)
            overwrite_manual = True
        row = for_table(row, set(existing or supabase.sample_row() or {}))
        files = [f for f in files if f.path in files_in(row)]  # a table without `components` cannot hold the pieces
    except SupabaseError as exc:
        return _failed(db, product_id, asset, str(exc), row, by, dry_run)
    if existing and not mine and not overwrite_manual:
        return Result(product_id, "skipped",
                      "Supabase already has a row for this product that this dashboard did not create "
                      "(probably entered by hand). It was not overwritten.", row)  # fmt: skip
    if existing and not again and ours is not None and is_current(ours, asset) and not differences(ours.payload, row):
        return Result(product_id, "skipped", "Already published, and nothing has changed.", row, model_path, thumbnail_path)

    note = " The app will show it as a box." if as_a_box else ""
    if without:
        note += f" {len(without)} of its pieces will be labelled boxes." if len(without) > 1 else " One of its pieces will be a labelled box."
    change = Change(
        product_id, "publish",
        f"Would upload {len(files)} files and {'update its row' if existing else 'add a new row'}.{note}",
        ("Updated." if existing else "Published.") + note, str(existing["id"]) if existing else None, row, row, files,
        sorted(files_in(existing) - files_in(row)) if existing and ours else [], asset.id, model_path, file_sha256(asset),
        thumbnail_path,
    )  # fmt: skip
    return write(db, supabase, change, by=by, dry_run=dry_run)


def _belongs_to_another(db: Session, row: dict[str, Any], product_id: int) -> bool:
    return db.scalar(
        select(Publication.id).where(Publication.supabase_id == str(row["id"]), Publication.product_id != product_id,
                                     Publication.status == "published").limit(1)
    ) is not None  # fmt: skip


def _row_and_files(db: Session, storage: Storage, image_client: httpx.Client, product: Any, asset: Asset,
                   ours: Publication | None, again: bool) -> tuple[dict[str, Any], list[File], str]:  # fmt: skip
    """The product's row and the files it needs, under addresses that no earlier version had."""
    cfg = load_config()
    store_name, category, primary_url = context(db, product)
    tries = len(db.scalars(select(Publication.id).where(Publication.product_id == product["id"])).all())
    fresh = f"-r{tries}" if again else ""  # published again: new addresses for the same files
    name = f"{handle(product['source_product_id'])}-{asset.id.hex[:8]}"
    model_path = f"models/{category}/{name}{fresh}.glb"
    if ours is not None and ours.asset_id == asset.id and ours.model_path and not again:
        # the same file keeps its address; another file gets a new one, or caches would serve the old model
        version = (file_sha256(asset) or "again")[:6]
        model_path = ours.model_path if is_current(ours, asset) else f"models/{category}/{name}-{version}.glb"
    photo, photo_url, _ = product_photo(db, product["id"])
    # another picture than the store's main one is another file: it gets another address
    version = photo.sha256 if photo else hashlib.sha256(photo_url.encode()).hexdigest() if photo_url != primary_url else ""
    thumbnail_path = f"thumbnails/{category}/{name}{f'-{version[:6]}' if version else ''}{fresh}.webp"

    def thumbnail() -> bytes:
        if photo is not None and photo.stored_path and storage.exists(photo.stored_path):
            picture = storage.path(photo.stored_path).read_bytes()
        else:
            picture = images.fetch(photo_url, image_client, get_settings().max_input_image_mb * 1024 * 1024)
        return images.to_webp(picture, cfg.thumbnail_max_px)

    def model(path: str) -> Callable[[], bytes]:
        return lambda: storage.path(path).read_bytes()

    files = [File(model_path, "model/gltf-binary", model(asset.web_path)), File(thumbnail_path, "image/webp", thumbnail)]
    piece_paths = {}
    for key, piece in piece_models(db, storage, product)[0].items():
        path = _live_piece_path(ours, piece_path(product, category, key, piece))
        if again:
            path = f"{piece_path(product, category, key, piece)[:-4]}{fresh}.glb"
        piece_paths[key] = path
        files.append(File(path, "model/gltf-binary", model(piece.web_path)))
    return build_row(product, store_name, category, cfg, model_path, thumbnail_path, piece_paths), files, photo_url


def _live_piece_path(ours: Publication | None, path: str) -> str:
    """The address the same file has in the app now: published again, it got `-r3` at its end."""
    known = files_in(ours.payload) if ours is not None else set()
    return next((p for p in sorted(known) if p == path or p.startswith(f"{path[:-4]}-r")), path)


def _failed(db: Session, product_id: int, asset: Asset | None, error: str, row: dict, by: str, dry_run: bool) -> Result:
    if not dry_run:
        db.add(Publication(product_id=product_id, asset_id=asset.id if asset else None, status="failed", error=error[:2000],
                           payload=row, published_by=by))  # fmt: skip
        db.flush()
    return Result(product_id, "failed", error, row)


def _like(ours: Publication, action: str, values: dict[str, Any], message: str, done: str) -> Change:
    """A change of the row only: the model and the picture stay as they are."""
    return Change(ours.product_id, action, message, done, ours.supabase_id, values, {**ours.payload, **values},
                  asset_id=ours.asset_id, model_path=ours.model_path, model_sha256=ours.model_sha256,
                  thumbnail_path=ours.thumbnail_path)  # fmt: skip


def _in_the_app(db: Session, supabase: Supabase, product_id: int) -> Publication:
    if not supabase.configured:
        raise JobError(NOT_CONFIGURED, 409)
    ours = our_publication(db, product_id)
    if ours is None:
        raise JobError("This product is not in the app", 409)
    return ours


def _offered(product: Any, hidden: bool) -> bool:
    """A product without a price cannot be offered: it is switched off and keeps its last price."""
    return bool(product["is_active"] and product["price"] and not hidden)


def hide(db: Session, supabase: Supabase, product_id: int, *, by: str, dry_run: bool = False) -> Result:
    ours = _in_the_app(db, supabase, product_id)
    if is_hidden(db, product_id):
        return Result(product_id, "skipped", "It is hidden already.")
    return write(db, supabase, _like(ours, "hide", {"is_active": False}, "Would switch it off in the app.", "Hidden from the app."),
                 by=by, dry_run=dry_run)  # fmt: skip


def show(db: Session, supabase: Supabase, product_id: int, *, by: str, dry_run: bool = False) -> Result:
    ours, product = _in_the_app(db, supabase, product_id), get_product(db, product_id)
    if not is_hidden(db, product_id):
        return Result(product_id, "skipped", "It is not hidden.")
    if product is None or not _offered(product, False):
        return Result(product_id, "skipped", "The store does not sell it now, or it has no price: it cannot be shown.")
    values = for_table({"is_active": True, "in_stock": product["in_stock"]}, set(ours.payload))
    return write(db, supabase, _like(ours, "show", values, "Would switch it on in the app.", "The app shows it again."), by=by,
                 dry_run=dry_run)  # fmt: skip


def take_off(db: Session, supabase: Supabase, product_id: int, *, by: str, dry_run: bool = False) -> Result:
    """Delete its row and its files from the app."""
    ours = _in_the_app(db, supabase, product_id)
    change = _like(ours, "delete", {}, "Would delete its row and its files from the app.", "Deleted from the app.")
    change.payload = {"name": ours.payload.get("name")}
    change.old_files = sorted(files_in(ours.payload) | {p for p in (ours.model_path, ours.thumbnail_path) if p})
    return write(db, supabase, change, by=by, dry_run=dry_run)


def refresh_one(db: Session, supabase: Supabase, product_id: int, columns: set[str], *, by: str, dry_run: bool = False) -> Result:
    """Price, stock and "still sold" of one product. No files are uploaded; what the store dropped, or a person hid,
    is switched off (never deleted)."""
    ours, product = _in_the_app(db, supabase, product_id), get_product(db, product_id)
    if product is None:
        return Result(product_id, "skipped", "The product does not exist.")
    values = for_table(
        {
            "currency": product["currency"] or "PKR",
            "price_checked_at": (product["price_checked_at"] or now_utc()).astimezone(UTC).isoformat(),
            "in_stock": product["in_stock"],
            "is_active": _offered(product, is_hidden(db, product_id)),
        },
        columns,
    )
    if product["price"]:
        values["price"] = decimal_text(product["price"], "0.01")
    return write(db, supabase, _like(ours, "refresh", values, "Would update price and stock.", "Price and stock are up to date."),
                 by=by, dry_run=dry_run)  # fmt: skip


def published_ids(db: Session) -> list[int]:
    ids = db.scalars(select(Publication.product_id).where(Publication.status == "published").distinct()).all()
    return [i for i in sorted(ids) if our_publication(db, i) is not None]


def refresh_published(db: Session, supabase: Supabase, by: str = "dashboard") -> dict[str, int]:
    """Bring price, stock and 'still sold' of every published product up to date in Supabase."""
    counts = {"updated": 0, "failed": 0}
    product_ids = published_ids(db)
    columns = set(supabase.sample_row() or {}) if product_ids else set()
    for product_id in product_ids:
        done = refresh_one(db, supabase, product_id, columns, by=by)
        counts["updated" if done.status == "published" else "failed"] += 1
    return counts


# ------------------------------------------------------------------------------ how everything stands


def standing(db: Session, storage: Storage, product_id: int) -> dict[str, Any] | None:
    """One product's one state, why it is held back, and what differs from what the app has."""
    reasons, asset, product = blockers(db, storage, product_id)
    if product is None:
        return None
    ours = our_publication(db, product_id)
    last = db.scalar(select(Publication).where(Publication.product_id == product_id).order_by(Publication.id.desc()).limit(1))
    changed: dict[str, tuple[Any, Any]] = {}
    if ours is not None and not reasons and asset is not None:
        changed = _changed(db, storage, product, asset, ours)
    if ours is not None and is_hidden(db, product_id):
        state = "hidden"
    elif ours is not None and reasons:
        state = "published_blocked"
    elif ours is not None:
        state = "update_ready" if changed else "published"
    else:
        state = "blocked" if reasons else "ready"
    return {
        "product_id": product_id, "title": product["title"], "retailer": product["retailer"], "state": state, "reasons": reasons,
        "asset_id": str(asset.id) if asset else None, "shown_as_a_box": bool(asset and shown_as_a_box(asset)),
        "pieces": parts.how_many(product), "boxes": sorted(piece_models(db, storage, product)[1].values()) if parts.is_set(product) else [],
        "may_stand_backwards": bool(asset and may_stand_backwards(asset)),
        "published_at": ours.created_at.isoformat() if ours else None, "published_by": ours.published_by if ours else None,
        "model_path": ours.model_path if ours else None, "supabase_id": ours.supabase_id if ours else None,
        "last_error": last.error if last and last.status == "failed" else None,
        "changed": {k: {"app": a, "here": b} for k, (a, b) in changed.items()},
    }  # fmt: skip


def _in_words(components: Any) -> str:
    """The pieces for a person: "Bed 193.0 x 213.4 x 121.9, 2 x Side table 45.0 x 40.0 x 50.0 (model 9f2c11)"."""
    out = []
    for _, part in parts.keyed(components):
        size = " x ".join(str(part.get(k)) for k in parts.SIZE)
        model = f" (model {str(part['model_path']).rsplit('/', 1)[-1][-10:-4]})" if part.get("model_path") else ""
        out.append(f"{part['quantity']} x {part['name']} {size}{model}" if (part.get("quantity") or 1) > 1 else f"{part['name']} {size}{model}")
    return ", ".join(out) or "one piece"


def _changed(db: Session, storage: Storage, product: Any, asset: Asset, ours: Publication) -> dict[str, tuple[Any, Any]]:
    store, category, _ = context(db, product)
    paths = {k: _live_piece_path(ours, piece_path(product, category, k, a)) for k, a in piece_models(db, storage, product)[0].items()}
    row = build_row(product, store, category, load_config(), ours.model_path or "", ours.thumbnail_path or "", paths)
    changed = differences(ours.payload, for_table(row, set(ours.payload)))
    if "components" in changed:
        changed["components"] = (_in_words(changed["components"][0]), _in_words(changed["components"][1]))
    if not is_current(ours, asset):
        changed["model"] = ("the model that is live", "a newer one")
    photo, url, _ = product_photo(db, product["id"])
    if photo is not None and photo.sha256 and ours.thumbnail_path and photo.sha256[:6] not in ours.thumbnail_path:
        changed["picture"] = ("the picture that is live", "another one")
    return changed


def overview(db: Session, storage: Storage) -> list[dict[str, Any]]:
    """Every product that has an approved model or is in the app, with what it needs."""
    ids = set(db.scalars(select(Asset.product_id).where(Asset.status == "approved", Asset.piece.is_(None))).all()) | set(published_ids(db))
    binned = set(db.scalars(select(ProductEdit.product_id).where(ProductEdit.deleted_at.is_not(None))))
    return [s for i in sorted(ids - binned) if (s := standing(db, storage, i)) is not None]
