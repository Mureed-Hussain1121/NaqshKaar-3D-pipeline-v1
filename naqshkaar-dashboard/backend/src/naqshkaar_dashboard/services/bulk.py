"""The same thing for many products, one after another, as a task: every product is finished before the next begins, so it
can be stopped at any point, and one that fails does not hold up the others."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout, machine
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import Asset, ProductPicture, Task
from naqshkaar_dashboard.services import (
    assets,
    flow,
    history,
    jobs,
    make,
    options,
    pictures,
    publish,
    tasks,
)
from naqshkaar_dashboard.services.jobs import JobError
from naqshkaar_dashboard.storage import Storage
from naqshkaar_dashboard.supabase import Supabase, SupabaseError

MOST = 2000
LIVE_WORDS = {"publish": "Publish", "again": "Publish again", "refresh": "Update price and stock", "hide": "Hide from the app",
              "show": "Show again", "delete": "Delete from the app"}  # fmt: skip


def supabase_client() -> Supabase:
    return Supabase.from_settings()


def live_action(db: Session, storage: Storage, supabase: Supabase, client: Any, product_id: int, action: str, *, by: str,
                dry_run: bool = False, columns: set[str] | None = None) -> publish.Result:  # fmt: skip
    """One of the six things a person can do to a product in the app. A connection that breaks is an answer, not a crash."""
    try:
        return _live_action(db, storage, supabase, client, product_id, action, by, dry_run, columns)
    except SupabaseError as exc:
        db.rollback()
        return publish.Result(product_id, "failed", str(exc))


def _live_action(db: Session, storage: Storage, supabase: Supabase, client: Any, product_id: int, action: str, by: str,
                 dry_run: bool, columns: set[str] | None) -> publish.Result:  # fmt: skip
    if action in ("publish", "again"):
        return publish.publish_product(db, storage, supabase, client, product_id, by=by, dry_run=dry_run, again=action == "again")
    if action == "refresh":
        if columns is None:
            columns = set(supabase.sample_row() or {}) if supabase.configured else set()
        return publish.refresh_one(db, supabase, product_id, columns, by=by, dry_run=dry_run)
    if action == "hide":
        return publish.hide(db, supabase, product_id, by=by, dry_run=dry_run)
    if action == "show":
        return publish.show(db, supabase, product_id, by=by, dry_run=dry_run)
    if action == "delete":
        return publish.take_off(db, supabase, product_id, by=by, dry_run=dry_run)
    raise JobError(f"Unknown action “{action}”")


def ask_live(db: Session, product_ids: list[int], action: str, by: str) -> Task:
    if action not in LIVE_WORDS:
        raise JobError(f"Unknown action “{action}”")
    ids = _some(product_ids)
    return tasks.add(db, "live", f"{LIVE_WORDS[action]}: {len(ids)} product(s)", {"ids": ids, "action": action}, by,
                     key=f"live {action} {ids}"[:500])  # fmt: skip


def _some(product_ids: list[int]) -> list[int]:
    ids = list(dict.fromkeys(product_ids))
    if not ids:
        raise JobError("Choose at least one product")
    if len(ids) > MOST:
        raise JobError(f"At most {MOST} products at once")
    return ids


@tasks.handler("live")
def live_task(run: tasks.Run) -> str | None:
    ids, action = run.params["ids"], run.params["action"]
    supabase, client = supabase_client(), make.picture_client()
    if not supabase.configured:
        raise tasks.Problem(publish.NOT_CONFIGURED)
    columns = set(supabase.sample_row() or {}) if action == "refresh" else None
    done = 0
    try:
        for product_id in run.left(ids):
            run.say(f"{LIVE_WORDS[action]}: {len(run._finished) + 1} of {len(ids)}", len(run._finished), len(ids))
            with run.item(product_id) as db:
                try:
                    result = live_action(db, run.storage, supabase, client, product_id, action, by=run.by, columns=columns)
                    title = (jobs.get_product(db, product_id) or {}).get("title", product_id)
                except JobError as exc:
                    run.went_wrong(f"#{product_id}: {exc}")
                    continue
                if result.status == "published":
                    done += 1
                elif result.status == "failed" and "cannot be reached" in result.message:
                    raise tasks.Problem(f"{result.message}. {done} of {len(ids)} are done; try again to go on.")
                else:
                    run.went_wrong(f"{title}: {result.message}")
    finally:
        supabase.close()
        client.close()
    run.result = {"done": done, "of": len(ids)}
    return f"{done} of {len(ids)} done" if done or not run.problems else None


# ------------------------------------------------------------------------------ the app version again


def ask_light(db: Session, asset_ids: list[str] | None, by: str) -> Task | None:
    """The file for the app again: for these models, or for every one that is out of date. None: there is nothing to do."""
    from sqlalchemy import select

    rows = db.scalars(select(Asset).order_by(Asset.created_at)).all()
    if asset_ids is None:
        ids = [str(a.id) for a in rows if assets.wants_new_light(a)]
        if not ids:
            return None
    else:
        ids = [str(a.id) for a in rows if str(a.id) in set(asset_ids) and a.fit_path]
        if not ids:
            raise JobError("These models have no fitted file yet: press Check again", 409)
    return tasks.add(db, "remake_light", f"Make the app version again: {len(ids)} model(s)", {"ids": ids}, by,
                     key=f"light {sorted(ids)}"[:500])  # fmt: skip


@tasks.handler("remake_light")
def light_task(run: tasks.Run) -> str | None:
    import uuid

    ids, done = run.params["ids"], 0
    for asset_id in run.left(ids):
        run.wait_for_room(get_settings().light_free_gb)
        run.say(f"Model {len(run._finished) + 1} of {len(ids)}, about 16 seconds each", len(run._finished), len(ids))
        with machine.HEAVY, run.item(asset_id) as db:
            asset = db.get(Asset, uuid.UUID(asset_id))
            if asset is None:
                continue
            try:
                good = assets.remake_light(db, run.storage, asset)
            except JobError as exc:
                run.went_wrong(f"{asset_id[:8]}: {exc}")
                continue
            if good:
                done += 1
                history.note(db, run.by, "light_made", product_id=asset.product_id, ref=asset_id)
            else:
                why = next((c["message"] for c in asset.checks if c["outcome"] == "fail" and c["code"] in assets.LIGHT_CODES), "")
                run.went_wrong(f"{asset_id[:8]}: {why}")
    run.result = {"done": done, "of": len(ids)}
    return f"{done} of {len(ids)} made" if done or not run.problems else None


# ------------------------------------------------------------------------------ models and pictures


def quality_params(db: Session, quality: str | None) -> dict[str, Any]:
    """The settings behind Fast, Normal and Best. The name goes along, so the time each takes can be told."""
    if quality is None:
        return {}
    presets = options.get(db, "presets")
    if quality not in presets:
        raise JobError("The quality is fast, normal or best")
    return {**presets[quality]["params"], "quality": quality}


def ask_models(db: Session, product_ids: list[int], engine_code: str, candidates: int | None, quality: str | None, by: str) -> Task:
    ids = _some(product_ids)
    jobs.usable_engine(db, engine_code)
    return tasks.add(db, "make_many", f"Make models: {len(ids)} product(s)",
                     {"ids": ids, "engine": engine_code, "candidates": candidates, "params": quality_params(db, quality)}, by,
                     key=f"make_many {ids} {engine_code} {quality}"[:500])  # fmt: skip


@tasks.handler("make_many")
def make_many(run: tasks.Run) -> str | None:
    """For each product: its best picture is found, cut out, and a job is queued (or a rug is built)."""
    p, made = run.params, 0
    shop, remover = None, make.background_remover()
    for product_id in run.left(p["ids"]):
        n = len(run._finished)
        run.say(f"Product {n + 1} of {len(p['ids'])}", n, len(p["ids"]))
        try:
            with tasks.session_scope(run.engine) as db:
                jobs.product_for_a_model(db, product_id)
                chosen = pictures.chosen(db, product_id)
                ready = chosen is not None and bool(chosen.cutout_path)
            if not ready:
                shop = shop or make.picture_shop()
                run.wait_for_room(get_settings().cutout_free_gb)
                run.say(f"Product {n + 1} of {len(p['ids'])}: {make.REMOVING}", n, len(p["ids"]))
                with machine.HEAVY:
                    flow.run(run.engine, run.storage, shop, remover, [product_id], engine_code=p["engine"], queue=False)
            with run.item(product_id) as db:
                chosen = pictures.chosen(db, product_id) or pictures.preselect(db, product_id)
                if chosen is None:
                    raise JobError("it has no picture that can be used")
                made += bool(make.ask(db, run.storage, product_id=product_id, picture_ids=[chosen.id], engine_code=p["engine"],
                                      candidates=p["candidates"], params=p["params"], by=run.by))  # fmt: skip
        except (JobError, cutout.CutoutModelMissing, cutout.OutOfMemory) as exc:
            run.went_wrong(f"#{product_id}: {exc}")
            with run.item(product_id):
                pass
    run.result = {"done": made, "of": len(p["ids"])}
    return f"{made} of {len(p['ids'])} are on their way" if made or not run.problems else None


@tasks.handler("fetch_pictures")
def fetch_pictures(run: tasks.Run) -> str:
    """Every picture on the store's page of one product. Its cut-outs are made when somebody needs them."""
    with tasks.session_scope(run.engine) as db:
        ids = [p.id for p in pictures.sync(db, run.params["product_id"]) if p.listed and p.origin == "store"]
    shop, fetched = make.picture_shop(), 0
    for picture_id in run.left(ids):
        run.say(f"Picture {len(run._finished) + 1} of {len(ids)}", len(run._finished), len(ids))
        with run.item(picture_id) as db:
            try:
                fetched += pictures.fetch(db, run.storage, shop, db.get(ProductPicture, picture_id))
            except pictures.StoreRefused as exc:
                raise tasks.Problem(str(exc)) from exc
            except pictures.TryLater as exc:
                run.went_wrong(str(exc))
    with tasks.session_scope(run.engine) as db:
        pictures.preselect(db, run.params["product_id"])
    return f"{fetched} new picture(s)"


@tasks.handler("continue")
def go_on(run: tasks.Run) -> str:
    """Everything that needs no person, product by product: pictures, cut-outs, checks, jobs."""
    with tasks.session_scope(run.engine) as db:
        ids = run.params.get("ids") or flow.selected(db) or flow.everything(db)
        flow.refresh_sizes(db)
        wanting = [f.product["id"] for f in flow.load(db, ids) if flow.decide(f).todo]
    shop, remover, total = make.picture_shop(), make.background_remover(), flow.Done(problems=[])
    for n, product_id in enumerate(run.left(wanting)):
        run.say(f"Product {n + 1} of {len(wanting)}", n, len(wanting))
        with tasks.session_scope(run.engine) as db:
            needs_cutting = any(flow.decide(f).todo == "prepare" for f in flow.load(db, [product_id]))
        if needs_cutting:
            run.wait_for_room(get_settings().cutout_free_gb)
        with machine.HEAVY:
            done = flow.run(run.engine, run.storage, shop, remover, [product_id], engine_code=get_settings().default_engine)
        for name in ("pictures", "cutouts", "queued", "built", "checked"):
            setattr(total, name, getattr(total, name) + getattr(done, name))
        for problem in done.problems or []:
            run.went_wrong(problem)
        with run.item(product_id):
            pass
    run.result = {k: v for k, v in total.__dict__.items() if k != "problems"}
    said = [f"{total.pictures} picture(s) fetched", f"{total.cutouts} cut out", f"{total.queued} job(s) queued", f"{total.built} built here"]
    return ", ".join(s for s in said if not s.startswith("0 ")) or "Nothing could go on by itself"
