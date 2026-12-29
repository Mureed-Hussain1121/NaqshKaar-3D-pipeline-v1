"""The stores and the scraper, from the dashboard. The scraper stays its own program in its own folder with its own .env: it is
started there, one run at a time, and says line by line what it does (its `scrape --events`). The dashboard never asks a
store itself, and never writes to the scraper's rows: what a person decides about a held change goes through the scraper too.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import scraper
from naqshkaar_dashboard.models import Task
from naqshkaar_dashboard.services import history, options, tasks
from naqshkaar_dashboard.services.jobs import JobError, get_product

WAYS = {
    "known": ("Update prices and stock", ["--known"]),
    "all": ("Read the whole store", ["--all"]),
    "try": ("Try it with five products", ["--limit", "5"]),
}
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
QUIET_SECONDS = 240  # longer than any pause between two requests: a run that says nothing for so long is not there any more
LATE_HOURS = 12  # the daily run is made up for when the dashboard is started within these hours
# What the scraper's program needs of our surroundings. Nothing else is handed over: no key and no address of ours.
_ENV = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
        "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL")  # fmt: skip


# ------------------------------------------------------------------------------ the scraper's program


def python_of(folder: Path) -> Path:
    for place in (folder / ".venv" / "Scripts" / "python.exe", folder / ".venv" / "bin" / "python"):
        if place.is_file():
            return place
    raise JobError(f"The scraper is not installed in {folder}: there is no .venv. Follow its README first", 409)


def _surroundings(folder: Path) -> dict[str, str]:
    env = {k: v for k in _ENV if (v := os.environ.get(k))}
    return {**env, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "PYTHONPATH": str(folder / "src")}


def command(folder: Path, *args: str) -> list[str]:
    return [str(python_of(folder)), "-m", "catalogue.cli", *args]


def folder_of(db: Session) -> Path:
    folder = Path(options.get(db, "scraper_folder"))
    if not (folder / "src" / "catalogue" / "cli.py").is_file():
        raise JobError(f"The scraper is not in {folder}: say where it is under Settings", 409)
    return folder


def ask(folder: Path, *args: str, timeout: float = 60) -> tuple[int, str, str]:
    """A short question to the scraper's program: (exit code, what it says, what it complains about)."""
    try:
        done = subprocess.run(  # noqa: S603 - a fixed program and words that were checked, no shell
            command(folder, *args), cwd=folder, env=_surroundings(folder), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
        )  # fmt: skip
    except subprocess.TimeoutExpired as exc:
        raise JobError(f"The scraper did not answer within {timeout:.0f} seconds", 504) from exc
    except OSError as exc:
        raise JobError(f"The scraper could not be started: {exc}", 409) from exc
    return done.returncode, done.stdout, done.stderr


def doctor(db: Session) -> dict[str, Any]:
    code, said, wrong = ask(folder_of(db), "doctor", "--json")
    try:
        return json.loads(said)
    except ValueError as exc:
        raise JobError(f"The scraper's check did not work: {(wrong or said).strip()[-400:] or f'it ended with {code}'}", 502) from exc


# ------------------------------------------------------------------------------ what there is


def _slug(store: str) -> str:
    if not SLUG.fullmatch(store) or store == scraper.OWN_STORE:
        raise JobError(f"Unknown store “{store}”", 404)
    return store


def overview(db: Session) -> dict[str, Any]:
    c, s = scraper.catalogue.c, scraper.stores.c
    held: dict[str, Counter[str]] = {}
    products: Counter[str] = Counter()
    clean: Counter[str] = Counter()
    for slug, reasons in db.execute(select(c.store_slug, c.review_reasons).where(c.is_active, c.deleted_at.is_(None))):
        products[slug] += 1
        clean[slug] += not reasons
        for code in {r.split(":", 1)[0] for r in reasons or []}:
            held.setdefault(slug, Counter())[code] += 1
    runs: dict[int, list[dict[str, Any]]] = {}
    for row in db.execute(text(
        "SELECT * FROM (SELECT r.*, row_number() OVER (PARTITION BY store_id ORDER BY id DESC) AS n FROM public.scrape_runs r) x "
        "WHERE n <= 5 ORDER BY id DESC")).mappings():  # fmt: skip
        runs.setdefault(row["store_id"], []).append({
            "id": row["id"], "status": row["status"], "started_at": row["started_at"].isoformat(),
            "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None, "found": row["urls_found"],
            "new": row["products_new"], "updated": row["products_updated"], "unchanged": row["products_unchanged"],
            "failed": row["products_failed"], "flagged": row["products_flagged"], "notes": row["notes"],
        })  # fmt: skip
    items = []
    for store_id, slug, name in db.execute(select(s.id, s.slug, s.name).where(s.slug != scraper.OWN_STORE).order_by(s.name)):
        items.append({
            "slug": slug, "name": name, "products": products[slug], "clean": clean[slug], "runs": runs.get(store_id, []),
            "held": [{"code": k, "count": n, "label": label(k)} for k, n in held.get(slug, Counter()).most_common()],
        })  # fmt: skip
    running = db.scalar(select(Task).where(Task.kind == "scrape", Task.status.in_(tasks.ACTIVE)).order_by(Task.id).limit(1))
    return {"stores": items, "schedule": options.get(db, "prices_every_day"), "folder": options.get(db, "scraper_folder"),
            "running": tasks.as_json(running) if running else None, "ways": {k: v[0] for k, v in WAYS.items()}}  # fmt: skip


def label(code: str) -> str:
    from naqshkaar_dashboard.services.publish import REVIEW_REASONS

    return REVIEW_REASONS.get(code, code.replace("_", " ").capitalize())


# how a person settles a reason, on the Stores page itself
FIX = {"set_parts_missing": "pieces", "category_conflict": "category", "unmapped_category": "category", "change_held": "change",
       "variant_picture_unknown": "picture"}  # fmt: skip


def held(db: Session, store: str | None, code: str, limit: int = 30, offset: int = 0) -> dict[str, Any]:
    """Products that wait for one reason, with what the store's page says, so that they can be settled in a row."""
    c = scraper.catalogue.c
    where = [c.is_active, c.deleted_at.is_(None),
             text("EXISTS (SELECT 1 FROM unnest(review_reasons) r WHERE split_part(r, ':', 1) = :code)").bindparams(code=code)]  # fmt: skip
    if store:
        where.append(c.store_slug == _slug(store))
    slugs = dict(db.execute(select(scraper.categories.c.id, scraper.categories.c.slug)).tuples().all())
    rows = db.execute(select(scraper.catalogue).where(*where).order_by(c.title, c.id)).mappings().all()
    items = []
    for p in rows[offset : offset + limit]:
        attributes = p["attributes"] or {}
        spec = attributes.get("spec") if isinstance(attributes.get("spec"), dict) else {}
        said = {k: v for k, v in spec.items() if re.search(r"dimension|size|width|depth|height|length|diameter|includes", k, re.I)}
        changes = attributes.get("held") if isinstance(attributes.get("held"), dict) else {}
        items.append({
            "id": p["id"], "title": p["title"], "store": p["store_slug"], "product_url": p["product_url"], "category": slugs.get(p["category_id"]),
            "price": str(p["price"]) if p["price"] is not None else None, "edit_version": p["edit_version"],
            "size_cm": [float(p[k]) if p[k] is not None else None for k in ("width_cm", "depth_cm", "height_cm")],
            "reasons": list(p["review_reasons"] or []), "page_says": dict(list(said.items())[:12]),
            "suggested": next((r.split(":", 1)[1] for r in p["review_reasons"] if r.startswith("category_conflict:")), None),
            "changes": [{"what": k, "old": _short(v.get("old")), "new": _short(v.get("new")), "since": v.get("since")} for k, v in changes.items()],
        })  # fmt: skip
    return {"code": code, "label": label(code), "fix": FIX.get(code, "size"), "total": len(rows), "items": items}


def _short(value: Any) -> Any:
    return f"{len(value)} pictures" if isinstance(value, list) else f"{value} pictures" if isinstance(value, int) else value


# ------------------------------------------------------------------------------ what a person can do


def decide(db: Session, product_id: int, what: str, accept: bool, by: str) -> str:
    """A strange change is right, or the store's mistake. The scraper writes it down (db/strange.py there)."""
    if what not in ("price", "name", "pictures"):
        raise JobError("A price, a name or pictures")
    product = get_product(db, product_id)
    if product is None:
        raise JobError(f"No product with id {product_id}", 404)
    code, said, wrong = ask(folder_of(db), "accept-change" if accept else "refuse-change", str(int(product_id)), "--what", what)
    if code != 0:
        raise JobError((wrong or said).strip()[-300:] or "The scraper refused", 409)
    history.note(db, by, "change_accepted" if accept else "change_refused", product_id=product_id, title=product["title"], after=what)
    return said.strip()


def start(db: Session, store: str, way: str, by: str) -> Task:
    if way not in WAYS:
        raise JobError("Update prices and stock, read the whole store, or try it")
    known = db.execute(select(scraper.stores.c.name).where(scraper.stores.c.slug == _slug(store))).scalar()
    if known is None:
        raise JobError(f"Unknown store “{store}”", 404)
    python_of(folder_of(db))
    return tasks.add(db, "scrape", f"{WAYS[way][0]}: {known}", {"store": store, "way": way}, by, key=f"scrape {store}")


def due(db: Session, now: datetime) -> list[str]:
    """The stores whose daily run is due at this moment (`now` in this computer's own time)."""
    return [store for store, _ in _waiting(db, now)]


def _waiting(db: Session, now: datetime) -> list[tuple[str, str]]:
    """Each store whose run is due, and the day the run belongs to: one missed late in the evening is made up for after
    midnight, and is still yesterday's."""
    plan = options.get(db, "prices_every_day")
    if not plan["on"] or not plan["stores"]:
        return []
    hour, minute = map(int, plan["at"].split(":"))
    today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    at = next((t for t in (today, today - timedelta(days=1)) if t <= now <= t + timedelta(hours=LATE_HOURS)), None)
    if at is None:
        return []
    day = at.date().isoformat()
    made = set(db.scalars(select(Task.params["daily"].astext).where(Task.kind == "scrape", Task.params["daily"].astext.is_not(None))))
    return [(s, day) for s in plan["stores"] if f"{day} {s}" not in made]


def start_due(db: Session, now: datetime | None = None) -> int:
    now = now or datetime.now().astimezone()
    count = 0
    for store, day in _waiting(db, now):
        try:
            task = start(db, store, "known", "every day")
        except JobError as exc:  # the scraper is gone: said once a day, not every minute
            task = tasks.add(db, "scrape", f"Update prices and stock: {store}", {"store": store, "way": "known"}, "every day")
            task.status, task.error, task.finished_at = "failed", str(exc), now
        task.params = {**task.params, "daily": f"{day} {store}"}
        db.flush()
        count += 1
    return count


# ------------------------------------------------------------------------------ a run, as a task


def _log(folder: Path, task_id: int, attempt: int = 0) -> Path:
    """What one run said. "Try again" is another run, with a file of its own."""
    return folder / (f"{task_id}-{attempt}.jsonl" if attempt else f"{task_id}.jsonl")


def _lines(path: Path, wait: Callable[[float], None], alive: Callable[[], bool]) -> Iterator[dict[str, Any] | None]:
    """What the run says, as it says it; None while it says nothing. Ends when the run has ended or is not there any more."""
    with path.open("r", encoding="utf-8", errors="replace") as file:
        rest = ""
        while True:
            running = alive()  # asked before reading: what it said last is still read
            piece = file.read()
            rest += piece
            *whole, rest = rest.split("\n")
            for line in whole:
                try:
                    said = json.loads(line)
                except ValueError:
                    continue
                if isinstance(said, dict):
                    yield said
            if not piece:
                if not running:
                    return
                yield None
                wait(1.0)


@tasks.handler("scrape")
def scrape(run: tasks.Run) -> str | None:
    """One run of the scraper. When the dashboard is restarted meanwhile, the scraper goes on by itself: what it says is in
    a file, and this goes on reading there."""
    store, way = str(run.params["store"]), str(run.params["way"])
    with tasks.session_scope(run.engine) as db:
        folder = folder_of(db)
    place = run.storage.root / "scraper"
    place.mkdir(parents=True, exist_ok=True)
    log = _log(place, run.id, int(run.params.get("attempt") or 0))
    process: subprocess.Popen[bytes] | None = None
    # it goes on, or it ended while the dashboard was away: then its last words are read, and the store is not asked again
    ours = log.is_file() and log.stat().st_mtime >= run.started_at.timestamp() - 1  # not one of another database's task
    goes_on = ours and (_ended(log) or time.time() - log.stat().st_mtime < QUIET_SECONDS)
    if not goes_on:
        run.say(f"Starting the scraper for {store}")
        with log.open("ab" if ours else "wb") as out:
            process = subprocess.Popen(  # noqa: S603 - a fixed program, a checked store name, no shell
                command(folder, "scrape", _slug(store), *WAYS[way][1], "--events"), cwd=folder, env=_surroundings(folder),
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
            )  # fmt: skip

    def alive() -> bool:
        if process is not None:
            return process.poll() is None
        return time.time() - log.stat().st_mtime < QUIET_SECONDS

    counts: dict[str, int] = {}
    requests, last, end, stopping = 0, "", None, False
    for said in _lines(log, run._sleep, alive):
        kind = (said or {}).get("event")
        if said is None:
            pass
        elif kind == "request":
            requests = int(said.get("number") or 0)
        elif kind == "product":
            counts, last = said.get("counts") or counts, str(said.get("title") or "")[:80]
        elif kind in ("end", "error"):
            end = said
        if said is None or kind in ("start", "request", "end", "error"):
            try:
                run.say(_words(requests, counts, last))
            except tasks.Cancelled:
                if not stopping:  # it ends before its next request; what it has read is saved
                    stopping = True
                    with contextlib.suppress(JobError):
                        ask(folder, "stop", _slug(store))
        if end is not None:  # its last word
            break
    if process is not None:
        process.wait(timeout=30)
    run.result = {"store": store, "counts": counts, "requests": requests, "status": (end or {}).get("status")}
    with tasks.session_scope(run.engine) as db:
        history.note(db, run.by, "scraper", ref=store, title=WAYS[way][0], after={"status": (end or {}).get("status"), **counts})
    if stopping:
        raise tasks.Cancelled
    if end is None:
        raise tasks.Problem("The scraper ended without a word. " + _tail(log))
    if end["event"] == "error":
        raise tasks.Problem(str(end.get("message"))[:1000])
    notes = [str(n) for n in end.get("notes") or []]
    if end.get("status") == "failed":
        raise tasks.Problem("; ".join(notes)[:1000] or "The run failed")
    for note in notes:
        run.went_wrong(note)
    return _words(requests, counts, "")


def _ended(log: Path) -> bool:
    return any(f'"event": "{kind}"' in _tail(log, 4000) for kind in ("end", "error"))


def _tail(log: Path, most: int = 600) -> str:
    data = log.read_bytes()[-most:].decode("utf-8", errors="replace")
    return data.strip()


def _words(requests: int, counts: dict[str, int], last: str) -> str:
    said = [f"{requests} request(s) to the store"] if requests else []
    if counts:
        said.append(f"{counts.get('products', 0)} products: {counts.get('new', 0)} new, {counts.get('updated', 0)} changed, {counts.get('errors', 0) + counts.get('rejected', 0)} not read")
        if counts.get("held"):
            said.append(f"{counts['held']} with a strange change")
    return "; ".join(said + ([last] if last else [])) or "Waiting for the store"


def log_of(storage_root: Path, task_id: int, most: int = 200) -> list[dict[str, Any]]:
    """The last lines of a run, for the page."""
    place = storage_root / "scraper"
    made = [p for p in (_log(place, int(task_id), n) for n in range(100)) if p.is_file()]
    if not made:
        return []
    path = max(made, key=lambda p: p.stat().st_mtime)
    out = []
    for line in _tail(path, 200_000).splitlines()[-most:]:
        try:
            said = json.loads(line)
        except ValueError:
            said = {"event": "text", "message": line[:300]}
        if isinstance(said, dict):
            out.append(said)
    return out


__all__ = ["decide", "doctor", "due", "held", "log_of", "overview", "python_of", "scrape", "start", "start_due"]
