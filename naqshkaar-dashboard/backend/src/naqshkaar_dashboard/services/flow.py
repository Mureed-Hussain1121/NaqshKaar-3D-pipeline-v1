"""Every product's way from the store to the app: where it is, what stops it, and who does what next.

    scraped -> size ok -> picture ok -> queued -> generated -> reviewed -> published

`overview` only reads. `run` does everything that needs no person and no GPU, and can be stopped and started at any
point: it never repeats finished work, never makes a second job while one is waiting, and never undoes a person's choice.

When a model's shape does not fit the listed size, `next_try` decides: another candidate of the same picture, then
another picture, and when none is left a person is asked to check the listed size.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import Engine, delete, select, text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout, flat, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import session_scope
from naqshkaar_dashboard.models import (
    ACTIVE_JOB_STATUSES,
    Asset,
    GenerationJob,
    ProductPicture,
    SelectedProduct,
    candidate_order,
)
from naqshkaar_dashboard.services import assets, jobs, pictures, publish, questions
from naqshkaar_dashboard.storage import Storage

log = logging.getLogger(__name__)

STAGES = ("scraped", "size_ok", "picture_ok", "queued", "generated", "reviewed", "published")
LIVE = ("received", "checking", "in_review", "approved")


@dataclass
class Step:
    stage: str  # the last stage it has finished
    who: str  # dashboard | person | gpu | store | nobody: who makes the next move
    action: str  # what that move is
    blocker: str | None = None  # why it does not go on by itself
    todo: str | None = None  # for `run`: prepare | recheck | check | flat | queue
    picture_id: int | None = None
    seed: int | None = None


@dataclass
class Facts:
    """Everything the decision needs about one product, loaded once."""

    product: Any
    category: str | None
    issues: list[publish.Issue]
    pictures: list[ProductPicture]
    assets: list[Asset]
    jobs: list[GenerationJob]
    published_asset: Any = None
    published_sha256: str | None = None  # which file of it
    engine_online: bool = True
    questions: dict[int, list[questions.Question]] = field(default_factory=dict)  # by picture id

    def problems(self, picture: ProductPicture | None) -> list[str]:
        return pictures.problems(picture, self.questions.get(picture.id, []) if picture is not None else [])


def _same_size(asset: Asset, product: Any) -> bool:
    then = (asset.target_width_cm, asset.target_depth_cm, asset.target_height_cm)
    return then == (product["width_cm"], product["depth_cm"], product["height_cm"])


def _failed(asset: Asset) -> set[str]:
    return {c["code"] for c in asset.checks or [] if c["outcome"] == "fail" and c["required"]}


def _prepared(f: Facts) -> bool:
    """Every picture worth it is fetched, and the best few are cut out."""
    listed = pictures.to_fetch(f.pictures)  # `run` fetches no more
    waiting = [p for p in listed if not p.error and not p.stored_path]
    cut = [p for p in listed if p.cutout_path]
    can = [p for p in listed if not p.error and p.stored_path]
    can = [p for p in can if not questions.open_ones(f.questions.get(p.id, []))] or can[:1]  # as cut_best does
    return bool(listed) and not waiting and len(cut) >= min(get_settings().cutouts_per_product, len(can))


def next_try(f: Facts) -> Step:
    """Every model so far was refused by the checks. Another candidate, another picture, or a person?"""
    s = get_settings()
    broken = [a for a in f.assets if _same_size(a, f.product) and a.status == "needs_correction" and not _failed(a)]
    if broken:  # nothing was found wrong with the model: the check itself stopped
        return Step("picture_ok", "person", "Press Check again on its page",
                    f"The check of a model stopped: {broken[0].check_error or 'unknown problem'}")  # fmt: skip
    made = [a for a in f.assets if _same_size(a, f.product) and a.status == "needs_correction"]
    tried: dict[int | None, int] = defaultdict(int)
    for asset in made:
        tried[asset.picture_id] += 1
    only_shape = bool(made) and all("scale_distortion" in _failed(a) for a in made)
    last = max(made, key=lambda a: a.created_at)
    by_id = {p.id: p for p in f.pictures}
    here = by_id.get(last.picture_id)
    why = "; ".join(sorted({c["label"] for a in made for c in a.checks if c["outcome"] == "fail" and c["required"]}))
    if f.category in flat.FLAT:  # made from its size and photo: another try gives the same model
        return Step("picture_ok", "person", "Correct its corners or cut-out, or choose another picture, then build it again",
                    f"It was not usable ({why}).")  # fmt: skip
    by_person = next((p for p in f.pictures if p.chosen and p.chosen_by), None)
    if by_person is not None and by_person.id not in tried and not f.problems(by_person):
        return Step("picture_ok", "dashboard", "Try the picture a person chose", todo="queue", picture_id=by_person.id)
    if here is not None and tried[here.id] < s.candidates and not f.problems(here):
        return Step("picture_ok", "dashboard", "Make another candidate from the same picture", todo="queue",
                    picture_id=here.id, seed=100 * tried[here.id] + 1)  # fmt: skip
    # another picture may show another colour: what a person chose is not swapped for it
    if len(tried) < s.pictures_to_try and by_person is None:
        for picture in f.pictures:
            if picture.id in tried or not picture.listed or picture.error or (picture.score or 0) < s.picture_min_score:
                continue
            if questions.open_ones(f.questions.get(picture.id, [])) or pictures.too_small(picture):
                continue  # only a person can say that it may be used
            if not picture.cutout_path:
                return Step("picture_ok", "dashboard", "Cut out the next picture", todo="prepare", picture_id=picture.id)
            if not f.problems(picture):
                return Step("picture_ok", "dashboard", "Try the next picture", todo="queue", picture_id=picture.id)
    if only_shape:
        worst = min(a.distortion or 0 for a in made)
        return Step("picture_ok", "person", "Check the listed size on the store's page, then set it (set-dimensions)",
                    blocker=f"Check the listed size: {len(made)} model(s) from {len(tried)} picture(s) all have another "
                            f"shape (at best ×{worst:.2f}).")  # fmt: skip
    return Step("picture_ok", "person", "Choose or correct a picture, then regenerate",
                blocker=f"No picture has given a usable model yet ({why}).")  # fmt: skip


def _person_decided(rejected: list[Asset], refused: list[Asset]) -> bool:
    """Is a person's rejection the last word, or have the checks refused something newer since?"""
    if not rejected or not refused:
        return bool(rejected)
    if any(a.reject_reason == "size_wrong" for a in rejected):
        return True  # no model of this size can be right
    newest = max(refused, key=lambda a: a.created_at)
    if newest.job_id is not None and any(a.job_id == newest.job_id for a in rejected):
        return True  # the same try
    return max(a.reviewed_at or a.created_at for a in rejected) >= newest.created_at


def _latest_try(models: list[Asset]) -> list[Asset]:
    newest = max(models, key=lambda a: a.created_at)
    return [a for a in models if a.job_id == newest.job_id]


def decide(f: Facts) -> Step:
    """Where this product is and what comes next. Pure: it looks only at `f`."""
    p = f.product
    live = sorted((a for a in f.assets if a.status in LIVE and _same_size(a, p)), key=candidate_order)
    # the model approved last is the one that is published (publish.approved_asset)
    approved = [a for a in live if a.status == "approved"]
    best = max(approved, key=lambda a: a.reviewed_at or a.created_at) if approved else live[0] if live else None
    on_the_way = [i for i in f.issues if i.kind not in ("picture", "size")]
    sizes = [i for i in f.issues if i.kind == "size"]

    if on_the_way:
        stage = "published" if f.published_asset else "scraped"
        first = on_the_way[0]
        who = "store" if first.kind == "store" else "person"
        action = ("Nothing to do: `publish-refresh` switches it off in the app" if f.published_asset
                  else "Wait until the store has it again") if who == "store" else "Correct the product in the scraper"  # fmt: skip
        return Step(stage, who, action, " ".join(i.message for i in on_the_way))
    if p["in_stock"] is False and not f.published_asset:
        return Step("scraped", "store", "Wait until the store has it again", "Sold out: no model is made for it now.")
    if sizes:
        return Step("scraped", "person", "Read the size on the store's page and set it (catalogue set-dimensions)",
                    " ".join(i.message for i in sizes))  # fmt: skip

    stale = [a for a in f.assets if a.status == "stale" or (a.status in LIVE and not _same_size(a, p))]
    if stale and not best:
        return Step("picture_ok", "dashboard", "Fit the model to the new size", "The size changed after the model was made.",
                    todo="recheck")  # fmt: skip

    if best is not None and best.status == "approved":
        if not best.web_path:
            return Step("generated", "person", "Press Check again on its page, then approve it",
                        "It was approved before the light file for the app existed.")  # fmt: skip
        if f.published_asset == best.id and f.published_sha256 == publish.file_sha256(best):
            return Step("published", "nobody", "Done")
        return Step("reviewed", "person", "Publish it", None)
    if any(j.status in ACTIVE_JOB_STATUSES for j in f.jobs):
        job = next(j for j in f.jobs if j.status in ACTIVE_JOB_STATUSES)
        waiting = job.status == "queued" and not f.engine_online
        return Step("queued", "gpu", f"The worker makes it ({job.engine_code}, {job.status})",
                    f"No worker for {job.engine_code} is online." if waiting else None)  # fmt: skip
    if best is not None and best.status in ("received", "checking"):
        return Step("queued", "dashboard", "Check the new model", best.check_error, todo="check")
    if best is not None:
        return Step("generated", "person", "Review it")

    unsure = [i for i in f.issues if i.kind == "picture"]
    chosen = next((x for x in f.pictures if x.chosen), None)
    if not _prepared(f) and not (chosen and chosen.chosen_by):
        if f.pictures and all(x.error for x in f.pictures):
            return Step("size_ok", "person", "Look at the product's page", f"No picture can be used: {f.pictures[0].error}")
        return Step("size_ok", "dashboard", "Fetch, judge and cut out the pictures", todo="prepare")
    if unsure:
        return Step("size_ok", "person", "Choose the picture of this colour or size", unsure[0].message)
    if chosen is not None and not chosen.cutout_path and not chosen.error:
        return Step("size_ok", "dashboard", "Cut out the chosen picture", todo="prepare", picture_id=chosen.id)
    why = f.problems(chosen)

    refused = [a for a in f.assets if a.status == "needs_correction" and _same_size(a, p)]
    rejected = [a for a in f.assets if a.status == "rejected" and _same_size(a, p)]
    if why:
        return Step("size_ok", "person", "Look at the cut-out: accept it, correct it or choose another picture", " ".join(why))
    last_job = max(f.jobs, key=lambda j: j.created_at, default=None)
    since = max([a.created_at for a in refused + rejected] + [a.reviewed_at for a in rejected if a.reviewed_at], default=None)
    if last_job is not None and last_job.status in ("failed", "cancelled") and (since is None or last_job.created_at > since):
        return Step("picture_ok", "person", "Read the job's log, then regenerate",
                    f"The last job was {last_job.status}" + (f": {last_job.error_message[:200]}" if last_job.error_message else "."))  # fmt: skip
    if _person_decided(rejected, refused):
        last = max(rejected, key=lambda a: (a.reject_reason == "size_wrong", a.reviewed_at or a.created_at))
        reason = assets.REJECT_REASONS.get(last.reject_reason or "", "Rejected")
        if last.reject_reason == "size_wrong":
            return Step("scraped", "person", "Read the size on the store's page and set it (catalogue set-dimensions)",
                        "A reviewer found the listed size wrong.")  # fmt: skip
        return Step("picture_ok", "person", "Regenerate it, or choose another picture first",
                    reason + (f": {last.review_note}" if last.review_note else "."))  # fmt: skip
    if refused:
        if any(assets.only_its_colours(a) for a in _latest_try(refused)):
            return Step("generated", "person", "Compare its corrected colours with the photo: use them, or regenerate",
                        "Only its colours were refused.")  # fmt: skip
        return next_try(f)
    if f.category in flat.FLAT:
        return Step("picture_ok", "dashboard", "Build it from its size and photo", todo="flat", picture_id=chosen.id)
    return Step("picture_ok", "dashboard", "Queue a job", todo="queue", picture_id=chosen.id)


# ------------------------------------------------------------------------------ loading


def _group(rows: Iterable[Any]) -> dict[int, list[Any]]:
    out: dict[int, list[Any]] = defaultdict(list)
    for row in rows:
        out[row.product_id].append(row)
    return out


def _only_a_test(asset: Asset) -> bool:
    """A refused model of the GPU test (gpu_test.py) is no try that counts; a good one may be approved like any other."""
    return asset.status in ("needs_correction", "rejected") and asset.job is not None and "gpu_test" in (asset.job.params or {})


def load(db: Session, product_ids: list[int]) -> list[Facts]:
    if not product_ids:
        return []
    c = scraper.products.c
    rows = {r["id"]: r for r in db.execute(select(scraper.products).where(c.id.in_(product_ids))).mappings()}
    slugs = dict(db.execute(select(scraper.categories.c.id, scraper.categories.c.slug)).tuples().all())
    photo = _group(db.scalars(select(ProductPicture).where(ProductPicture.product_id.in_(product_ids))))
    made = _group(db.scalars(select(Asset).where(Asset.product_id.in_(product_ids))))
    queue = _group(db.scalars(select(GenerationJob).where(GenerationJob.product_id.in_(product_ids))))
    sent = {
        row.product_id: row
        for row in db.execute(
            text(
                "SELECT DISTINCT ON (product_id) product_id, asset_id, model_sha256 FROM studio.publications "
                "WHERE status = 'published' AND product_id = ANY(:ids) ORDER BY product_id, created_at DESC"
            ),
            {"ids": product_ids},
        )
    }
    asked = questions.of(db, [p for rows_ in photo.values() for p in rows_])
    online = {code for worker in jobs.online_workers(db) for code in worker.engines or []}
    out = []
    for product_id in product_ids:
        product = rows.get(product_id)
        if product is None:
            continue
        ordered = pictures.in_order(photo[product_id], asked)
        active = [j for j in queue[product_id] if j.status in ACTIVE_JOB_STATUSES]
        out.append(Facts(
            product=product, category=slugs.get(product["category_id"]),
            issues=publish.product_issues(product, slugs.get(product["category_id"]), ordered),
            pictures=ordered, assets=[a for a in made[product_id] if not _only_a_test(a)], jobs=queue[product_id], published_asset=sent[product_id].asset_id if product_id in sent else None,
            published_sha256=sent[product_id].model_sha256 if product_id in sent else None,
            engine_online=all(j.engine_code in online for j in active),
            questions={p.id: asked[p.id] for p in ordered},
        ))  # fmt: skip
    return out


def selected(db: Session) -> list[int]:
    return list(db.scalars(select(SelectedProduct.product_id).order_by(SelectedProduct.position)))


def select_products(db: Session, product_ids: list[int]) -> int:
    """The list of products the team works on now (from `catalogue targets`). Replaces the list, nothing else."""
    known = set(db.scalars(select(scraper.products.c.id).where(scraper.products.c.id.in_(product_ids))))
    missing = [i for i in product_ids if i not in known]
    if missing:
        raise jobs.JobError(f"No product with id {', '.join(map(str, missing))}", 404)
    db.execute(delete(SelectedProduct))
    for position, product_id in enumerate(dict.fromkeys(product_ids)):
        db.add(SelectedProduct(product_id=product_id, position=position))
    db.flush()
    return len(known)


def everything(db: Session) -> list[int]:
    """Every product still sold, and whatever was ever modelled or published."""
    return list(
        db.execute(
            text(
                "SELECT id FROM public.products WHERE is_active "
                "OR id IN (SELECT product_id FROM studio.publications) ORDER BY id"
            )
        ).scalars()
    )


def overview(db: Session, *, all_products: bool = False, only: set[int] | None = None) -> dict[str, Any]:
    """What the Flow page and `naqshkaar-dashboard flow` show."""
    chosen = selected(db)
    ids = everything(db) if all_products or not chosen else chosen
    ids = [i for i in ids if only is None or i in only]
    stores = dict(db.execute(select(scraper.stores.c.id, scraper.stores.c.name)).tuples().all())
    items, counts, waiting = [], dict.fromkeys(STAGES, 0), defaultdict(int)
    for f in load(db, ids):
        step = decide(f)
        counts[step.stage] += 1
        waiting[step.who] += 1
        best = min(f.assets, key=candidate_order, default=None)
        items.append({
            "product_id": f.product["id"], "title": f.product["title"], "store": stores.get(f.product["store_id"]),
            "category": f.category, "price": str(f.product["price"]) if f.product["price"] is not None else None,
            "in_stock": f.product["in_stock"], "product_url": f.product["product_url"],
            "asset_id": str(best.id) if best else None,
            **{k: v for k, v in asdict(step).items() if k in ("stage", "who", "action", "blocker")},
        })  # fmt: skip
    return {
        "stages": [{"code": s, "here": counts[s]} for s in STAGES],
        "waiting_for": dict(waiting),
        "selected": len(chosen),
        "showing": "all" if all_products or not chosen else "selected",
        "items": items,
    }


# ------------------------------------------------------------------------------ doing


def build_flat(db: Session, storage: Storage, picture: ProductPicture) -> Asset:
    """A rug, mirror or picture from its listed size and the straightened photo, as a model to be checked."""
    import hashlib
    import uuid

    from PIL import Image

    product = jobs.get_product(db, picture.product_id)
    kind = jobs.category_slug(db, product["category_id"])
    if kind not in flat.FLAT:
        raise jobs.JobError(f"A {kind} is not flat")
    if not picture.mask_path:
        raise jobs.JobError("The picture has no cut-out yet", 409)
    with Image.open(storage.path(picture.mask_path)) as mask:
        mask.load()
    img = pictures.original(storage, picture)
    corners = (picture.cutout_meta or {}).get("corners") or flat.find_corners(mask)
    size = {k: float(product[f"{k}_cm"]) / 100 for k in ("width", "depth", "height")}
    data = flat.build(kind, img, mask, corners, **size)
    sha256 = hashlib.sha256(data).hexdigest()
    asset_id = uuid.uuid4()
    asset = Asset(
        id=asset_id, product_id=picture.product_id, picture_id=picture.id, engine_code="flat", status="received",
        glb_path=f"assets/{asset_id}.glb", size_bytes=len(data), sha256=sha256, candidate=0,
        target_width_cm=product["width_cm"], target_depth_cm=product["depth_cm"], target_height_cm=product["height_cm"],
        runtime_meta={"corners": [list(c) for c in corners]}, worker_scores={}, metrics={},
    )  # fmt: skip
    storage.write(asset.glb_path, data)
    db.add(asset)
    db.flush()
    return asset


@dataclass
class Done:
    pictures: int = 0
    cutouts: int = 0
    queued: int = 0
    built: int = 0
    checked: int = 0
    stale: int = 0
    problems: list[str] | None = None


def refresh_sizes(db: Session) -> int:
    """Models whose product changed size become stale and are fitted again. Returns how many products that were."""
    count = assets.mark_stale(db)
    for asset in db.scalars(select(Asset).where(Asset.status == "stale")):
        product = jobs.get_product(db, asset.product_id)
        if product is not None and product["is_active"]:
            assets.check_again(asset)
    db.flush()
    return count


def advance_one(db: Session, storage: Storage, product_id: int, engine_code: str, *, priority: int = 0) -> str | None:
    """Queue, build or try again for one product, if that is what comes next. Needs no network and no cut-out."""
    # one at a time per product: two runs at once must not queue the same thing twice
    db.execute(text("SELECT pg_advisory_xact_lock(726001, :id)"), {"id": product_id})
    facts = load(db, [product_id])
    step = decide(facts[0]) if facts else None
    if step is None or step.todo not in ("queue", "flat"):
        return None
    picture = db.get(ProductPicture, step.picture_id)
    if not picture.chosen and not any(p.chosen_by for p in facts[0].pictures if p.chosen):
        pictures.set_chosen(db, picture, None)
    if step.todo == "flat":
        build_flat(db, storage, picture)
    else:
        jobs.create_picture_job(db, storage, picture=picture, engine_code=engine_code, priority=priority,
                                params={"seed": step.seed} if step.seed else None, note=step.action)  # fmt: skip
    return step.todo


def after_checks(engine: Engine, storage: Storage) -> int:
    """Called when models have been checked: start the next try for those that were refused."""
    with session_scope(engine) as db:
        rows = db.execute(
            text(
                "SELECT DISTINCT a.product_id, j.engine_code FROM studio.assets a "
                "JOIN studio.generation_jobs j ON j.id = a.job_id "
                "WHERE a.status = 'needs_correction' AND j.protocol >= 2 AND j.status = 'succeeded' "
                "AND NOT jsonb_exists(j.params, 'gpu_test') "  # a test is measured, not repeated
                "AND j.id = (SELECT id FROM studio.generation_jobs l WHERE l.product_id = a.product_id "
                "            ORDER BY created_at DESC LIMIT 1)"
            )
        ).all()
    started = 0
    for product_id, engine_code in rows:
        try:
            with session_scope(engine) as db:
                started += advance_one(db, storage, product_id, engine_code) == "queue"
        except (jobs.JobError, ValueError) as exc:  # the others still get their next try
            log.warning("product %s: no next try was started: %s", product_id, exc)
    return started


def cut_best(db: Session, storage: Storage, remover: cutout.Remover, product_id: int, wanted: int | None = None) -> int:
    """Cut out the best few pictures, whichever is asked for now and the chosen one. The server goes on to the next
    picture by itself, so that one must be ready; one that only a person may allow can wait. Returns how many were made."""
    rows = [p for p in pictures.all_of(db, product_id) if p.listed and p.stored_path and not p.error]
    asked = questions.of(db, rows)
    free = [p for p in rows if not questions.open_ones(asked[p.id])] or rows[:1]
    todo = free[: get_settings().cutouts_per_product] + [p for p in rows if p.id == wanted or p.chosen]
    return pictures.cut_out(db, storage, remover, list({p.id: p for p in todo}.values()))


def run(engine: Engine, storage: Storage, shop: pictures.PictureShop | None, remover: cutout.Remover | None,
        product_ids: list[int], *, engine_code: str, say: Callable[[str], None] = lambda line: None,
        queue: bool = True) -> Done:  # fmt: skip
    """Everything that can be done without a person or a GPU. Each step is saved as it finishes."""
    done = Done(problems=[])
    with session_scope(engine) as db:
        done.stale = refresh_sizes(db)
    done.checked += assets.check_pending(engine, storage, limit=1000)

    wanting: list[tuple[int, int | None]] = []
    with session_scope(engine) as db:
        for f in load(db, product_ids):
            step = decide(f)
            if step.todo == "prepare":
                wanting.append((f.product["id"], step.picture_id))
    if shop is not None:
        closed: set[str] = set()  # why a picture server is not asked any more, each said once
        for n, (product_id, _) in enumerate(wanting, 1):
            with session_scope(engine) as db:
                ids = [p.id for p in pictures.to_fetch(pictures.sync(db, product_id))]
            fetched = 0
            for picture_id in ids:
                with session_scope(engine) as db:
                    try:
                        fetched += pictures.fetch(db, storage, shop, db.get(ProductPicture, picture_id))
                    except pictures.StoreRefused as exc:
                        if str(exc) not in closed:  # other stores' pictures are still fetched
                            closed.add(str(exc))
                            done.problems.append(str(exc))
                        break
                    except pictures.TryLater as exc:
                        done.problems.append(f"product {product_id}: {exc}")
            done.pictures += fetched
            if fetched:
                say(f"[{n}/{len(wanting)}] product {product_id}: {fetched} picture(s) fetched")
    if remover is not None:
        for n, (product_id, wanted) in enumerate(wanting, 1):
            with session_scope(engine) as db:
                try:
                    made = cut_best(db, storage, remover, product_id, wanted)
                except (cutout.CutoutModelMissing, RuntimeError) as exc:
                    done.problems.append(str(exc))
                    break
                pictures.preselect(db, product_id)
            done.cutouts += made
            if made:
                say(f"[{n}/{len(wanting)}] product {product_id}: {made} cut-out(s) made")
    if queue:
        for product_id in product_ids:
            try:
                with session_scope(engine) as db:
                    what = advance_one(db, storage, product_id, engine_code)
            except (jobs.JobError, ValueError) as exc:
                done.problems.append(f"product {product_id}: {exc}")
                continue
            done.queued += what == "queue"
            done.built += what == "flat"
        if done.built:
            done.checked += assets.check_pending(engine, storage, limit=1000)
    return done


# ------------------------------------------------------------------------------ the calibration set

# Eight pieces that are hard in different ways: (name, categories, words of which one must appear in the title,
# material or colour; None = no condition)
CALIBRATION: list[tuple[str, set[str], tuple[str, ...] | None]] = [
    ("fabric sofa", {"sofa"}, ("fabric", "velvet", "jute", "linen", "suede", "boucle")),
    ("dark velvet chair", {"armchair", "chair"}, ("velvet", "black", "navy", "dark", "grey", "brown", "green", "blue")),
    ("wardrobe", {"wardrobe", "wardrobe_wooden"}, None),
    ("king bed", {"bed_king"}, None),
    ("glass or metal table", {"coffee_table", "side_table", "dining_table", "desk"}, ("glass", "metal", "steel", "chrome", "iron")),
    ("thin-legged table", {"side_table", "coffee_table", "desk", "nightstand"},
     ("metal frame", "pipe", "iron", "slim leg", "thin leg")),  # not a closed box
    ("office chair", {"study_chair"}, None),
    ("L-shaped sofa", {"sofa_set_l_corner"}, None),
]  # fmt: skip


def fits(kind: tuple[str, set[str], tuple[str, ...] | None], f: Facts) -> bool:
    _, categories, words = kind
    about = " ".join(str(f.product[k] or "") for k in ("title", "material", "color", "description")).lower()
    # whole words: "environment" is not iron
    return f.category in categories and (not words or any(re.search(rf"\b{w}", about) for w in words))


def calibration(db: Session) -> list[tuple[str, int | None, str]]:
    """(kind, product id or None, title or why none fits) for the eight kinds; never the same product twice.
    From the products the team works on, when they are chosen."""
    ids = selected(db) or everything(db)
    ready = {}
    for f in load(db, ids):
        chosen = next((p for p in f.pictures if p.chosen), None)
        if decide(f).stage not in ("scraped", "size_ok") and not f.problems(chosen):
            ready[f.product["id"]] = f
    out, used = [], set()
    for kind in CALIBRATION:
        name, best = kind[0], None
        for product_id, f in ready.items():
            if product_id in used or not fits(kind, f):
                continue
            score = next((x.score or 0.0 for x in f.pictures if x.chosen), 0.0)
            if best is None or score > best[0]:
                best = (score, product_id, f.product["title"])
        if best is None:
            out.append((name, None, "no product of this kind has a good size and picture yet"))
        else:
            used.add(best[1])
            out.append((name, best[1], best[2]))
    return out
