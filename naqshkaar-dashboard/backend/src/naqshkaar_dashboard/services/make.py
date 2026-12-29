"""Making a model of a product, from whatever pictures a person chose: the one way in, for every page and command.

A picture that has its cut-out (or is transparent already) goes into the queue at once. Any other is fetched and its
background is removed first; that is a task, because it takes about 35 seconds. Rugs, mirrors and pictures are built
here from their size and photo, without the GPU.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout, flat, machine, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import Asset, GenerationJob, ProductPicture, Task
from naqshkaar_dashboard.services import flow, jobs, pictures, tasks
from naqshkaar_dashboard.services.jobs import JobError
from naqshkaar_dashboard.storage import Storage

REMOVING = "Removing the background, about 35 seconds"


@dataclass
class Made:
    """What came of it: a job in the queue, a model that was built here, or a task that prepares the pictures first."""

    job: GenerationJob | None = None
    asset: Asset | None = None
    task: Task | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "job_id": str(self.job.id) if self.job else None,
            "asset_id": str(self.asset.id) if self.asset else None,
            "task_id": self.task.id if self.task else None,
            "message": REMOVING if self.task else None,
        }


def store_pictures(db: Session, product_id: int, image_ids: list[int]) -> list[ProductPicture]:
    """Our rows for pictures of the store's page, by the scraper's ids."""
    c = scraper.product_images.c
    urls = dict(db.execute(select(c.id, c.source_url).where(c.product_id == product_id, c.id.in_(image_ids))).tuples().all())
    for image_id in image_ids:
        if image_id not in urls:
            raise JobError(f"Picture {image_id} does not belong to product {product_id}")
    rows = {p.source_url: p for p in pictures.sync(db, product_id)}
    return [rows[urls[i]] for i in image_ids]


def ask(db: Session, storage: Storage, *, product_id: int, picture_ids: list[int], engine_code: str,
        candidates: int | None = None, params: dict[str, Any] | None = None, priority: int = 0,
        by: str | None = None, note: str = "Asked for by a person") -> Made:  # fmt: skip
    """The first picture is the main one. Everything that can be refused is refused here, before any work starts."""
    first = db.get(ProductPicture, picture_ids[0]) if picture_ids else None
    product = jobs.product_for_a_model(db, product_id, first.piece if first is not None and first.product_id == product_id else None)
    is_flat = jobs.category_slug(db, product["category_id"]) in flat.FLAT
    if not picture_ids:
        raise JobError("Choose at least one picture")
    if len(set(picture_ids)) != len(picture_ids):
        raise JobError("The same picture was chosen twice")
    if not is_flat:
        jobs.check_number(jobs.usable_engine(db, engine_code), len(picture_ids), params)
    if candidates is not None and not 1 <= candidates <= jobs.MAX_CANDIDATES:
        raise JobError(f"Between 1 and {jobs.MAX_CANDIDATES} candidates")
    chosen = [db.get(ProductPicture, i) for i in picture_ids]
    for picture_id, picture in zip(picture_ids, chosen, strict=True):
        if picture is None or picture.product_id != product_id:
            raise JobError(f"Picture {picture_id} does not belong to product {product_id}")
        if picture.piece != chosen[0].piece:
            raise JobError("The pictures show different pieces of the set: make one model per piece")
        if picture.origin == "set" and not picture.cutout_path:
            raise JobError("Say first where this piece is in the photo of the set: “Click the object”, or draw a box around it", 409)
    wish = {"product_id": product_id, "picture_ids": picture_ids, "engine": engine_code, "candidates": candidates,
            "params": params or {}, "priority": priority, "note": note}  # fmt: skip
    for picture in chosen:
        _use_its_own_transparency(db, storage, picture)
    if all(p.cutout_path and storage.exists(p.cutout_path) for p in chosen):
        return _finish(db, storage, wish)
    key = f"make {product_id} {picture_ids} {engine_code} {candidates} {sorted((params or {}).items(), key=str)}"
    task = tasks.add(db, "make_model", f"Prepare the picture of “{product['title']}”", wish, by, key=key[:500])
    return Made(task=task)


def _use_its_own_transparency(db: Session, storage: Storage, picture: ProductPicture) -> None:
    """The store's picture without a background is its own cut-out."""
    if picture.cutout_path or not picture.stored_path or not storage.exists(picture.stored_path):
        return
    if pictures.original(storage, picture).mode == "RGBA":
        pictures.cut_out(db, storage, NO_REMOVER, [picture])


class _NoRemover:
    name, licence = "none", "none"

    def masks(self, files):  # pragma: no cover - a transparent picture never asks for a mask
        raise RuntimeError("this picture has a background")


NO_REMOVER = _NoRemover()


def _finish(db: Session, storage: Storage, wish: dict[str, Any]) -> Made:
    chosen = [db.get(ProductPicture, i) for i in wish["picture_ids"]]
    product = jobs.product_for_a_model(db, wish["product_id"], chosen[0].piece)
    if jobs.category_slug(db, product["category_id"]) in flat.FLAT:
        try:
            return Made(asset=flow.build_flat(db, storage, chosen[0]))
        except ValueError as exc:
            raise JobError(str(exc)) from exc
    made = db.scalars(select(Asset.id).where(Asset.product_id == wish["product_id"])).all()
    params = {"seed": 100 * len(made) + 1, **wish["params"]}  # never the same model again
    return Made(job=jobs.create_picture_job(
        db, storage, picture=chosen[0], more=chosen[1:], engine_code=wish["engine"], candidates=wish["candidates"],
        params=params, priority=wish["priority"], note=wish["note"]))  # fmt: skip


def again(db: Session, storage: Storage, job: GenerationJob, by: str | None) -> Made:
    """Try again. A job of the old kind was made from the store's raw photo, which the worker refuses: the new one is
    made from the cut-out of the same photo."""
    if job.status not in jobs.RETRYABLE_FROM:
        raise JobError(f"Only a finished job can be run again; this one is {job.status}", 409)
    if not jobs.made_from_a_raw_photo(job):
        return Made(job=jobs.retry_job(db, storage, job))
    rows = {p.source_url: p for p in pictures.sync(db, job.product_id)}
    chosen = [rows[i.source_url].id for i in job.inputs if i.source_url in rows]
    if not chosen:
        raise JobError("The store no longer shows the picture of this job: choose another one", 409)
    # the old settings, but not its number of pictures: that was another way to use them
    params = {k: v for k, v in (job.params or {}).items() if k != "several_pictures"}
    return ask(db, storage, product_id=job.product_id, picture_ids=chosen[: jobs.MAX_PICTURES], engine_code=job.engine_code,
               params=params, priority=job.priority, by=by, note=f"Job {str(job.id)[:8]} again, from the cut-out")  # fmt: skip


# ------------------------------------------------------------------------------ the tasks


def picture_client() -> httpx.Client:
    s = get_settings()
    return httpx.Client(headers={"User-Agent": s.image_user_agent}, timeout=s.image_timeout_seconds, follow_redirects=True)


def picture_shop() -> pictures.PictureShop:
    return pictures.PictureShop(picture_client(), get_settings().picture_gap_seconds)


def background_remover() -> cutout.Remover:
    return cutout.BiRefNet(get_settings().cutout_model)


def fetch_and_cut(run: tasks.Run, picture_ids: list[int], shop: pictures.PictureShop | None = None) -> None:
    """Fetch what is missing, then remove the backgrounds. Every picture is saved as soon as it is finished."""
    for n, picture_id in enumerate(run.left(f"fetch {i}" for i in picture_ids)):
        run.say("Fetching the picture from the store", n, 2 * len(picture_ids))
        with run.item(picture_id) as db:
            picture = db.get(ProductPicture, int(picture_id.split()[1]))
            if picture is None:
                raise tasks.Problem("The picture was deleted meanwhile")
            if picture.stored_path and run.storage.exists(picture.stored_path):
                continue
            shop = shop or picture_shop()
            try:
                pictures.fetch(db, run.storage, shop, picture)
            except (pictures.StoreRefused, pictures.TryLater) as exc:
                raise tasks.Problem(str(exc)) from exc
    remover = background_remover()
    for n, picture_id in enumerate(run.left(f"cut {i}" for i in picture_ids)):
        while True:
            with tasks.session_scope(run.engine) as db:
                picture = db.get(ProductPicture, int(picture_id.split()[1]))
                ready = bool(picture.cutout_path and run.storage.exists(picture.cutout_path))
                if picture.error:
                    raise tasks.Problem(f"The picture cannot be used: {picture.error}")
                needs_model = not ready and pictures.original(run.storage, picture).mode != "RGBA"
            if needs_model:
                run.wait_for_room(get_settings().cutout_free_gb)
            run.say(REMOVING, len(picture_ids) + n, 2 * len(picture_ids))
            try:
                with machine.HEAVY, run.item(picture_id) as db:
                    pictures.cut_out(db, run.storage, remover, [db.get(ProductPicture, picture.id)])
                break
            except cutout.OutOfMemory as exc:
                run.say(f"Waiting: {exc}")
                run.pause(30)
            except cutout.CutoutModelMissing as exc:
                raise tasks.Problem(str(exc)) from exc


@tasks.handler("make_model")
def make_model(run: tasks.Run) -> str:
    fetch_and_cut(run, run.params["picture_ids"])
    if not run.was_done("make"):
        with run.item("make") as db:
            made = _finish(db, run.storage, run.params)
            run.result = {k: v for k, v in made.as_json().items() if v}
    return "In the queue for the GPU" if run.result.get("job_id") else "Built from its size and photo"


@tasks.handler("cut_out")
def cut_out_task(run: tasks.Run) -> str:
    """Only the cut-outs, for the pictures a person asked for."""
    fetch_and_cut(run, run.params["picture_ids"])
    return "Cut out"
