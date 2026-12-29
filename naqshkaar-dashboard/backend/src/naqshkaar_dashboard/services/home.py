"""The first page: what needs a person, each with a number and where to go."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import scraper
from naqshkaar_dashboard.models import Asset, GenerationJob, Task, Worker
from naqshkaar_dashboard.services import assets, bin, flow, jobs, publish, tasks
from naqshkaar_dashboard.storage import Storage

HELD_FOR_SIZE = ("dimension", "multiple_dimension", "set_parts_missing")


def failed_jobs(db: Session) -> int:
    """Products whose latest job failed, and that have no newer model."""
    return db.execute(text(
        "SELECT count(*) FROM (SELECT DISTINCT ON (product_id, piece) product_id, piece, status, created_at FROM studio.generation_jobs "
        "WHERE deleted_at IS NULL ORDER BY product_id, piece, created_at DESC) j WHERE status = 'failed' AND NOT EXISTS ("
        "SELECT 1 FROM studio.assets a WHERE a.product_id = j.product_id AND a.piece IS NOT DISTINCT FROM j.piece AND a.deleted_at IS NULL "
        "AND a.status IN ('in_review', 'approved') AND a.created_at > j.created_at)"
    )).scalar_one()  # fmt: skip


def overview(db: Session, storage: Storage) -> dict[str, Any]:
    chosen = flow.selected(db)
    facts = flow.load(db, chosen) if chosen else []
    steps = [(f, flow.decide(f)) for f in facts]
    pictures = sum(1 for _, s in steps if s.who == "person" and s.stage in ("size_ok", "picture_ok"))
    looking = db.scalar(select(func.count(func.distinct(Asset.product_id))).where(Asset.status == "in_review")) or 0
    old_light = sum(assets.wants_new_light(a) for a in db.scalars(select(Asset).where(Asset.status.in_(("approved", "in_review")))))
    standing = publish.overview(db, storage)
    states = [i["state"] for i in standing]
    c = scraper.catalogue.c
    reasons = db.scalars(select(c.review_reasons).where(c.is_active, c.deleted_at.is_(None), func.cardinality(c.review_reasons) > 0))
    held = sum(any(code.startswith(HELD_FOR_SIZE) for code in found) for found in reasons)
    last = db.scalar(select(func.max(c.last_scraped_at)).where(c.store_slug != scraper.OWN_STORE))
    online = jobs.online_workers(db)
    seen = db.scalar(select(func.max(Worker.last_seen_at)))

    def need(code: str, count: int, label: str, button: str, to: str) -> dict[str, Any]:
        return {"code": code, "count": count, "label": label, "button": button, "to": to}

    return {
        "needs": [
            need("models", looking, "models to look at", "Review them", "/review"),
            need("pictures", pictures, "pictures to choose or correct", "Choose", "/review?only=pictures"),
            need("failed", failed_jobs(db), "jobs failed", "See why", "/jobs?status=failed"),
            need("light", old_light, "app versions made by an older tool", "Make them again", "/publish?do=light"),
            need("backwards", sum(i["may_stand_backwards"] for i in standing), "approved models may stand the wrong way round", "Look at them",
                 "/publish?state=backwards"),
            need("ready", states.count("ready"), "ready to publish", "Publish", "/publish?state=ready"),
            need("changed", states.count("update_ready"), "changed since they were published", "Publish again", "/publish?state=update_ready"),
            need("sizes", held, "products held back for their size", "Set the sizes", "/products?held=size"),
        ],
        "in_the_app": sum(s in ("published", "update_ready", "published_blocked") for s in states),
        "hidden": states.count("hidden"),
        "gpu": {"online": [{"id": w.id, "gpu": w.gpu_name} for w in online], "last_seen": seen.isoformat() if seen else None,
                "waiting_jobs": db.scalar(select(func.count()).select_from(GenerationJob).where(GenerationJob.status == "queued")) or 0},
        "last_price_update": last.isoformat() if last else None,
        "working_list": {"products": len(chosen), "stages": [{"code": s, "here": sum(x.stage == s for _, x in steps)} for s in flow.STAGES]},
        "tasks": [tasks.as_json(t) for t in db.scalars(select(Task).where(Task.status.in_(tasks.ACTIVE)).order_by(Task.created_at))],
        "bin": bin.count(db),
    }  # fmt: skip
