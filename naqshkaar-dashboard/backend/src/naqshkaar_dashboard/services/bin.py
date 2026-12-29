"""Deleting, with a way back: for 30 days everything deleted is in the bin, with "Put back". After that, or with "Delete
for good", its files go too.

What is live in the app is taken off the app first (services/publish.py). A store's product cannot leave the scraper's
tables: deleted for good it stays in the bin, without pictures and models of ours, and is never offered again.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import scraper
from naqshkaar_dashboard.models import (
    ACTIVE_JOB_STATUSES,
    Asset,
    GenerationJob,
    JobInput,
    ProductEdit,
    ProductPicture,
    Publication,
)
from naqshkaar_dashboard.services import edits, history, jobs, pictures, publish
from naqshkaar_dashboard.services.jobs import JobError, get_product, now_utc
from naqshkaar_dashboard.storage import Storage

DAYS = 30
KINDS: dict[str, Any] = {"product": ProductEdit, "model": Asset, "picture": ProductPicture, "job": GenerationJob}
ALL = {"include_deleted": True}


def _find(db: Session, kind: str, ref: str) -> Any:
    if kind not in KINDS:
        raise JobError(f"Unknown kind “{kind}”", 404)
    try:
        key: Any = uuid.UUID(ref) if kind in ("model", "job") else int(ref)
    except ValueError as exc:
        raise JobError("There is no such thing", 404) from exc
    if kind == "product":
        if get_product(db, key) is None:
            raise JobError(f"No product with id {key}", 404)
        return edits._edit_row(db, key, None)
    model = KINDS[kind]
    row = db.scalar(select(model).where(model.id == key).execution_options(**ALL))
    if row is None:
        raise JobError("There is no such thing", 404)
    return row


def _title(db: Session, kind: str, row: Any) -> str:
    product = get_product(db, row.product_id)
    name = product["title"] if product else f"Product {row.product_id}"
    if kind == "picture":
        return f"{name}: picture {row.position + 1}"
    if kind == "model":
        return f"{name}: model {str(row.id)[:8]}"
    if kind == "job":
        return f"{name}: job {str(row.id)[:8]}"
    return name


def live(db: Session, kind: str, row: Any) -> Publication | None:
    """The publication that shows it in the app now, if any."""
    if kind not in ("product", "model"):
        return None
    ours = publish.our_publication(db, row.product_id)
    return ours if ours is not None and (kind == "product" or ours.asset_id == row.id) else None


def put(db: Session, kind: str, ref: str, by: str) -> Any:
    """Into the bin. The caller has taken it off the app already when it was live (`live`)."""
    row = _find(db, kind, ref)
    if row.deleted_at is not None:
        raise JobError("It is in the bin already", 409)
    if live(db, kind, row) is not None:
        raise JobError("It is in the app now: take it off the app first", 409)
    if kind == "job" and row.status in ACTIVE_JOB_STATUSES:
        jobs.cancel_job(row)
    if kind == "product":
        for job in db.scalars(select(GenerationJob).where(GenerationJob.product_id == row.product_id,
                                                          GenerationJob.status.in_(ACTIVE_JOB_STATUSES))):  # fmt: skip
            jobs.cancel_job(job)
        edits._touched(row, by)
    was_chosen = kind == "picture" and row.chosen
    if was_chosen:
        row.chosen, row.chosen_by = False, None
    row.deleted_at, row.deleted_by = now_utc(), by
    db.flush()
    if was_chosen:  # the next best one, or the product would stand without a main picture
        if row.piece is None:
            pictures.preselect(db, row.product_id)
        else:
            pictures.next_of_a_piece(db, row.product_id, row.piece)
    if kind == "model":
        from naqshkaar_dashboard.services import assets

        assets._set_model_status(db, row.product_id)
    history.note(db, by, "binned", product_id=row.product_id, ref=ref, title=_title(db, kind, row), before=kind)
    return row


def back(db: Session, kind: str, ref: str, by: str) -> Any:
    row = _find(db, kind, ref)
    if row.deleted_at is None:
        raise JobError("It is not in the bin", 409)
    if kind == "product" and _emptied(db, row.product_id):
        raise JobError("It was deleted for good", 409)
    row.deleted_at = row.deleted_by = None
    if kind == "product":
        edits._touched(row, by)
    db.flush()
    if kind == "model":
        from naqshkaar_dashboard.services import assets

        assets._set_model_status(db, row.product_id)
    history.note(db, by, "put_back", product_id=row.product_id, ref=ref, title=_title(db, kind, row), after=kind)
    return row


def _emptied(db: Session, product_id: int) -> bool:
    edit = db.get(ProductEdit, product_id)
    return bool(edit and (edit.about or {}).get("_for_good"))


def listing(db: Session) -> list[dict[str, Any]]:
    """Everything in the bin, the latest first, with the day it goes for good."""
    out = []
    for kind, model in KINDS.items():
        for row in db.scalars(select(model).where(model.deleted_at.is_not(None)).execution_options(**ALL)):
            if kind == "product" and _emptied(db, row.product_id):
                continue
            product_bin = kind != "product" and db.scalar(
                select(ProductEdit.deleted_at).where(ProductEdit.product_id == row.product_id)
            )
            out.append({
                "kind": kind, "ref": str(row.product_id if kind == "product" else row.id), "product_id": row.product_id,
                "title": _title(db, kind, row), "deleted_at": row.deleted_at.isoformat(), "deleted_by": row.deleted_by,
                "goes_at": (row.deleted_at + timedelta(days=DAYS)).isoformat(), "with_its_product": bool(product_bin),
            })  # fmt: skip
    return sorted(out, key=lambda r: r["deleted_at"], reverse=True)


# ------------------------------------------------------------------------------ for good


def _still_used(db: Session, paths: Iterable[str]) -> set[str]:
    """Files other rows need too: one photo can belong to two colours, a job keeps the cut-out it was given."""
    paths = [p for p in paths if p]
    if not paths:
        return set()
    found: set[str] = set()
    for column in (ProductPicture.stored_path, ProductPicture.cutout_path, ProductPicture.mask_path, JobInput.stored_path,
                   Asset.glb_path, Asset.fit_path, Asset.web_path, Asset.worker_web_path):  # fmt: skip
        found |= set(db.scalars(select(column).where(column.in_(paths)).execution_options(**ALL)))
    return found


def files_of(kind: str, row: Any) -> list[str]:
    if kind == "model":
        return [p for p in (row.glb_path, row.fit_path, row.web_path, row.worker_web_path, f"assets/{row.id}.photo.webp",
                            f"assets/{row.id}.web.glb", f"assets/{row.id}.dressed.glb") if p]  # fmt: skip
    if kind == "picture":
        return [p for p in (row.stored_path, row.cutout_path, row.mask_path) if p]
    return []


def for_good(db: Session, storage: Storage, kind: str, ref: str, by: str) -> int:
    """Delete it and its files. Only from the bin. Returns how many files went. The rows go first and the files after the
    commit: a crash in between leaves a file nobody needs (Settings, "Free up space"), never a row without its file."""
    row = _find(db, kind, ref)
    if row.deleted_at is None:
        raise JobError("Put it in the bin first", 409)
    if live(db, kind, row) is not None:
        raise JobError("It is in the app now: take it off the app first", 409)
    title, product_id = _title(db, kind, row), row.product_id
    paths: list[str] = []
    if kind == "product":
        for part in ("model", "picture"):
            model = KINDS[part]
            for each in db.scalars(select(model).where(model.product_id == product_id).execution_options(**ALL)).all():
                paths += files_of(part, each)
                db.delete(each)
        db.flush()
        for job in db.scalars(select(GenerationJob).where(GenerationJob.product_id == product_id).execution_options(**ALL)).all():
            paths += [i.stored_path for i in job.inputs]
            db.delete(job)
        db.flush()
        product = get_product(db, product_id)
        db.execute(text("DELETE FROM studio.selected_products WHERE product_id = :i"), {"i": product_id})
        if product is not None and edits.is_own(product):  # its row is ours
            db.execute(delete(Publication).where(Publication.product_id == product_id))
            db.delete(row)
            db.flush()
            db.execute(delete(scraper.products).where(scraper.products.c.id == product_id))
        else:
            row.about = {"_for_good": {"by": by, "at": now_utc().isoformat()}}
    else:
        paths += files_of(kind, row)
        if kind == "job":
            paths += [i.stored_path for i in row.inputs]
        db.delete(row)
    db.flush()
    gone = sorted(set(paths) - _still_used(db, set(paths)))
    history.note(db, by, "deleted", product_id=product_id, ref=ref, title=title, before={"kind": kind, "files": len(gone)})
    db.commit()
    for path in gone:
        storage.path(path).unlink(missing_ok=True)
    return len(gone)


def sweep(db: Session, storage: Storage) -> int:
    """What has been in the bin for 30 days goes for good. A product that is live again by mistake stays."""
    cutoff, count = now_utc() - timedelta(days=DAYS), 0
    for item in listing(db):
        if item["deleted_at"] < cutoff.isoformat():
            try:
                for_good(db, storage, item["kind"], item["ref"], f"dashboard (after {DAYS} days)")
                count += 1
            except JobError:
                db.rollback()
    return count


def count(db: Session) -> int:
    return sum(
        db.scalar(select(func.count()).select_from(model).where(model.deleted_at.is_not(None)).execution_options(**ALL)) or 0
        for model in KINDS.values()
    )
