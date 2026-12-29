"""Who did what, when, before and after. Written in the same transaction as the change itself, so it cannot lie."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard.models import Activity
from naqshkaar_dashboard.services.jobs import now_utc

WORDS = {
    "product_changed": "changed the product", "product_added": "added the product", "product_copied": "copied the product",
    "reason_accepted": "said it is right as it is", "pieces_changed": "changed the pieces",
    "picture_added": "added a picture", "picture_marked": "marked a picture", "picture_chosen": "chose the main picture",
    "picture_accepted": "accepted a picture", "picture_moved": "changed the order of the pictures", "mask_saved": "corrected a cut-out",
    "model_asked": "asked for a model", "model_uploaded": "brought a model", "model_approved": "approved a model",
    "model_rejected": "sent a model back", "model_turned": "turned a model", "model_painted": "changed a model's colours",
    "model_dressed": "dressed the bed", "picture_piece": "said which piece a picture shows",
    "piece_model": "used the model of the same piece sold alone", "model_split": "split the model of a set", "light_made": "made the app version again", "job_cancelled": "cancelled a job",
    "published": "published", "refreshed": "updated price and stock in the app", "hidden": "hid it from the app",
    "shown": "showed it in the app again", "taken_off": "deleted it from the app", "binned": "put in the bin",
    "put_back": "put back from the bin", "deleted": "deleted for good", "selected": "changed the working list",
    "key_made": "made a key", "key_revoked": "revoked a key", "setting": "changed a setting", "backup": "made a backup",
    "freed": "freed up space", "scraper": "ran the scraper",
    "change_accepted": "took a strange change of the store over", "change_refused": "kept ours against a strange change of the store",
}  # fmt: skip


def plain(value: Any) -> Any:
    """A value as JSON can hold it."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [plain(v) for v in value]
    return value


def note(db: Session, who: str | None, what: str, *, product_id: int | None = None, ref: Any = None,
         title: str | None = None, before: Any = None, after: Any = None) -> None:  # fmt: skip
    if what not in WORDS:
        raise ValueError(f"unknown kind of activity: {what}")
    db.add(Activity(who=who or "dashboard", what=what, product_id=product_id, ref=None if ref is None else str(ref),
                    title=title, before=plain(before), after=plain(after)))  # fmt: skip


def ago(when: datetime | None) -> str:
    """"a minute ago", for "Changed by Faiq a minute ago"."""
    if when is None:
        return "before"
    minutes = int((now_utc() - when).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return "a minute ago" if minutes == 1 else f"{minutes} minutes ago"
    hours = minutes // 60
    if hours < 24:
        return "an hour ago" if hours == 1 else f"{hours} hours ago"
    return f"on {when:%d %B}"


def read(db: Session, *, product_id: int | None = None, limit: int = 100, before_id: int | None = None) -> list[dict[str, Any]]:
    stmt = select(Activity).order_by(Activity.id.desc()).limit(limit)
    if product_id is not None:
        stmt = stmt.where(Activity.product_id == product_id)
    if before_id is not None:
        stmt = stmt.where(Activity.id < before_id)
    return [
        {"id": a.id, "at": a.at.isoformat(), "who": a.who, "what": a.what, "words": WORDS.get(a.what, a.what),
         "product_id": a.product_id, "ref": a.ref, "title": a.title, "before": a.before, "after": a.after}
        for a in db.scalars(stmt)
    ]  # fmt: skip
