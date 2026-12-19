"""A product's pictures: fetch them politely, judge them for 3D use, cut the product out, choose the best.

    store's picture list --sync--> rows --fetch--> scores --cut out--> mask + cut-out --preselect--> chosen

Everything here can be run again at any time. A picture is downloaded once, a cut-out is made once, and a choice or a
mask made by a person is never replaced by the dashboard.
"""

from __future__ import annotations

import hashlib
import io
import time
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout, images, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import ProductPicture
from naqshkaar_dashboard.services.jobs import JobError, category_slug, get_product
from naqshkaar_dashboard.storage import Storage

NOTE_TEXT = {
    "nothing_found": "The cut-out is empty.",
    "other_things_removed": "Other things in the picture were left out; one is nearly as big as the product.",
    "holes_filled": "Parts that looked like background were filled in (glass, a mirror or a pale panel?).",
    "touches_the_edge": "The product runs out of the picture: it may not be whole.",
    "very_small": "The product is very small in the picture.",
}


class StoreRefused(Exception):
    """A picture server answered 429 or 403 three times, or cannot be reached: ask it nothing more in this run."""


class TryLater(Exception):
    """Nothing is known about the picture: the connection dropped, or the server had a problem of its own."""


class PictureShop:
    """Downloads from the stores' picture servers: one at a time, at least `gap` seconds apart per host, longer
    after a 429 or 403, and not at all after three of them."""

    def __init__(self, client: httpx.Client, gap: float, *, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):  # fmt: skip
        self.client, self.gap, self._sleep, self._clock = client, gap, sleep, clock
        self._next: dict[str, float] = {}
        self._refusals: dict[str, int] = {}
        self._failures: dict[str, int] = {}  # in a row
        self.forbidden: dict[str, list[int]] = {}  # pictures refused since the host last gave one

    def get(self, url: str) -> bytes:
        host = urlsplit(url).netloc
        limit = get_settings().max_input_image_mb * 1024 * 1024
        forbidden = False
        while True:
            if self._refusals.get(host, 0) >= 3:
                raise StoreRefused(f"{host} refused three requests; try again tomorrow")
            if self._failures.get(host, 0) >= 3:
                raise StoreRefused(f"{host} cannot be reached now; run again later")
            wait = self._next.get(host, 0.0) - self._clock()
            if wait > 0:
                self._sleep(wait)
            try:
                data = images.fetch(url, self.client, limit)
                self._failures[host] = 0
                self.forbidden[host] = []
                return data
            except images.ImageFetchError as exc:
                if exc.status in (403, 429):
                    count = self._refusals[host] = self._refusals.get(host, 0) + 1
                    self._next[host] = self._clock() + 30.0 * 2**count
                    if exc.status == 403 and forbidden and count < 3:
                        raise  # twice for this one picture: it is this picture, not us
                    forbidden = forbidden or exc.status == 403
                    continue
                dropped = isinstance(exc.__cause__, httpx.HTTPError)
                if not dropped and (exc.status is None or 400 <= exc.status < 500):
                    self._failures[host] = 0
                    raise  # gone, or too large: the picture's own fault
                self._failures[host] = self._failures.get(host, 0) + 1
                raise TryLater(str(exc)) from exc
            finally:
                self._next[host] = max(self._next.get(host, 0.0), self._clock() + self.gap)


def best_first(p: ProductPicture) -> tuple:
    """Pictures the store removed come last."""
    return not p.listed, -(p.score or 0.0), p.position, p.id


def all_of(db: Session, product_id: int) -> list[ProductPicture]:
    rows = db.scalars(select(ProductPicture).where(ProductPicture.product_id == product_id)).all()
    return sorted(rows, key=best_first)


def chosen(db: Session, product_id: int) -> ProductPicture | None:
    return db.scalar(
        select(ProductPicture).where(ProductPicture.product_id == product_id, ProductPicture.chosen)
    )


def sync(db: Session, product_id: int) -> list[ProductPicture]:
    """One row per picture on the product's page. A picture that left the page is kept, marked as not listed."""
    rows = {p.source_url: p for p in all_of(db, product_id)}
    listed = db.execute(
        select(scraper.product_images.c.source_url, scraper.product_images.c.position)
        .where(scraper.product_images.c.product_id == product_id)
        .order_by(scraper.product_images.c.position)
    ).all()
    for url, position in listed:
        picture = rows.get(url)
        if picture is None:
            picture = rows[url] = ProductPicture(
                product_id=product_id, source_url=url, scores={}, cutout_meta={}, chosen=False
            )
            db.add(picture)
        picture.position, picture.listed = position, True
    on_page = {url for url, _ in listed}
    for url, picture in rows.items():
        if url not in on_page:
            picture.listed = False
    db.flush()
    return all_of(db, product_id)


def _is_set(product) -> bool:
    return len(product["components"] or []) > 1


def fetch(db: Session, storage: Storage, shop: PictureShop, picture: ProductPicture) -> bool:
    """Download and judge one picture. False when it was already there. An error is kept on the picture only when it
    is the picture's own; TryLater and StoreRefused say nothing about it."""
    if picture.stored_path and storage.exists(picture.stored_path):
        return False
    try:
        data = shop.get(picture.source_url)
        img = cutout.open_picture(data)
    except StoreRefused:
        # what it refused just before may be as good as any: those are asked for again in the next run
        for picture_id in shop.forbidden.pop(urlsplit(picture.source_url).netloc, []):
            earlier = db.get(ProductPicture, picture_id)
            if earlier is not None:
                earlier.error = earlier.score = None
        raise
    except (images.ImageFetchError, cutout.PictureError) as exc:
        picture.error, picture.score = str(exc)[:500], 0.0
        if getattr(exc, "status", None) == 403:
            shop.forbidden.setdefault(urlsplit(picture.source_url).netloc, []).append(picture.id)
        return True
    digest = hashlib.sha256(data).hexdigest()
    picture.sha256, picture.stored_path = digest, f"pictures/{digest}"
    if not storage.exists(picture.stored_path):
        storage.write(picture.stored_path, data)
    picture.width_px, picture.height_px = img.size
    picture.error = None
    picture.scores = cutout.judge(img)
    picture.score = picture.scores["total"]
    return True


def original(storage: Storage, picture: ProductPicture) -> Image.Image:
    if not picture.stored_path or not storage.exists(picture.stored_path):
        raise JobError("This picture has not been downloaded yet", 409)
    return cutout.open_picture(storage.path(picture.stored_path).read_bytes())


def _store_cutout(db: Session, storage: Storage, picture: ProductPicture, img: Image.Image, mask: Image.Image,
                  meta: dict) -> None:  # fmt: skip
    product = get_product(db, picture.product_id)
    rgba = cutout.compose(img, mask)
    mask_png = cutout.png(mask)
    # content-addressed: an earlier version a job used stays exactly as it was
    picture.mask_path = f"masks/{hashlib.sha256(mask_png).hexdigest()}.png"
    picture.cutout_path = f"cutouts/{hashlib.sha256(rgba).hexdigest()}.png"
    storage.write(picture.mask_path, mask_png)
    storage.write(picture.cutout_path, rgba)
    picture.cutout_meta = {**meta, "made_at": datetime.now(UTC).isoformat()}
    picture.scores = cutout.judge(img, mask, is_set=_is_set(product))
    picture.score = picture.scores["total"]


def cut_out(db: Session, storage: Storage, remover: cutout.Remover, pictures: list[ProductPicture]) -> int:
    """Make the missing cut-outs of `pictures`. A store picture that is already transparent is used as it is."""
    todo: list[tuple[ProductPicture, Image.Image]] = []
    for picture in pictures:
        if picture.cutout_path and storage.exists(picture.cutout_path):
            continue
        if not picture.stored_path:
            continue
        img = original(storage, picture)
        if img.mode == "RGBA":
            _finish(db, storage, picture, img, img.getchannel("A"), "the store's own transparent picture", None)
        else:
            todo.append((picture, img))
    if todo:
        # colours of one product often share a picture: the same file is cut out once, also across products
        files = list(dict.fromkeys(p.stored_path for p, _ in todo))
        known = {path: storage.path(_raw_mask(path, remover)) for path in files}
        new = [path for path in files if not known[path].is_file()]
        for path, mask in zip(new, remover.masks([storage.path(p) for p in new]) if new else [], strict=True):
            storage.write(_raw_mask(path, remover), cutout.png(mask))
        for picture, img in todo:
            with Image.open(known[picture.stored_path]) as raw:
                mask = raw.convert("L").copy()
            _finish(db, storage, picture, img, mask, remover.name, remover.licence)
    return len(todo)


def _raw_mask(stored_path: str, remover: cutout.Remover) -> str:
    """Where the remover's own mask of this file is kept, before it is cleaned for one product."""
    tool = hashlib.sha256(remover.name.encode()).hexdigest()[:8]
    return f"masks/raw/{stored_path.rsplit('/', 1)[-1]}-{tool}.png"


def _finish(db: Session, storage: Storage, picture: ProductPicture, img: Image.Image, mask: Image.Image,
            made_by: str, licence: str | None) -> None:  # fmt: skip
    product = get_product(db, picture.product_id)
    if mask.size != img.size:  # a picture turned upright by its EXIF data
        mask = mask.resize(img.size)
    mask, notes = cutout.clean_mask(mask, category_slug(db, product["category_id"]), is_set=_is_set(product))
    try:
        _store_cutout(db, storage, picture, img, mask, {"made_by": made_by, "licence": licence, "notes": notes})
    except cutout.PictureError as exc:
        picture.error, picture.score = str(exc), 0.0


def preselect(db: Session, product_id: int) -> ProductPicture | None:
    """Choose the best picture, unless a person has chosen one that still exists."""
    rows = all_of(db, product_id)
    now = next((p for p in rows if p.chosen), None)
    if now is not None and now.chosen_by:
        return now
    usable = [p for p in rows if p.listed and p.stored_path and not p.error]
    ready = [p for p in usable if p.cutout_path]
    best = (ready or usable or [None])[0]
    if best is not None and best is not now:
        set_chosen(db, best, None)
    return best


def set_chosen(db: Session, picture: ProductPicture, by: str | None) -> None:
    for other in db.scalars(
        select(ProductPicture).where(ProductPicture.product_id == picture.product_id, ProductPicture.chosen)
    ):
        other.chosen = False
    db.flush()  # one chosen picture per product is a unique index: clear the old one first
    picture.chosen, picture.chosen_by = True, by
    db.flush()


def choose(db: Session, picture: ProductPicture, by: str) -> None:
    if picture.error or not picture.stored_path:
        raise JobError("This picture could not be used: " + (picture.error or "not downloaded yet"), 409)
    set_chosen(db, picture, by)


def accept(picture: ProductPicture, by: str) -> None:
    if not picture.cutout_path:
        raise JobError("There is no cut-out yet", 409)
    picture.accepted_by = by


def save_mask(db: Session, storage: Storage, picture: ProductPicture, data: bytes, by: str) -> None:
    """A mask a person corrected. Only its transparency is used; the colours always come from the store's file."""
    img = original(storage, picture)
    try:
        with Image.open(io.BytesIO(data)) as sent:
            sent.load()
            mask = sent.getchannel("A") if sent.mode in ("RGBA", "LA") else sent.convert("L")
            mask = mask.copy()
    except (OSError, Image.DecompressionBombError) as exc:
        raise JobError(f"The mask is not a picture: {exc}") from exc
    if abs(mask.width / mask.height - img.width / img.height) > 0.02:
        raise JobError("The mask does not have the picture's shape")
    if mask.size != img.size:
        mask = mask.resize(img.size, Image.Resampling.BILINEAR)
    meta = {k: v for k, v in (picture.cutout_meta or {}).items() if k in ("made_by", "licence", "corners")}
    try:
        _store_cutout(db, storage, picture, img.convert("RGB"), mask, {**meta, "edited_by": by, "notes": []})
    except cutout.PictureError as exc:
        raise JobError(str(exc)) from exc
    picture.accepted_by = by


def problems(picture: ProductPicture | None) -> list[str]:
    """Why a person should look at this picture before a model is made from it (empty: go ahead)."""
    if picture is None:
        return ["No picture can be used."]
    if picture.error:
        return [picture.error]
    if not picture.cutout_path:
        return ["No cut-out yet."]
    if picture.accepted_by:
        return []
    found = [NOTE_TEXT[n["code"]] for n in picture.cutout_meta.get("notes", []) if n.get("look")]
    if (picture.scores or {}).get("drawing"):
        found.append("It looks like a drawing, not a photo.")
    if min(picture.width_px or 0, picture.height_px or 0) < get_settings().picture_min_px:
        found.append(f"The picture is small ({picture.width_px} x {picture.height_px} px).")
    return found
