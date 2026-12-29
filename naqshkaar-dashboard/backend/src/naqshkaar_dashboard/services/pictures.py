"""A product's pictures: fetch them politely, judge them for 3D use, cut the product out, choose the best.

    store's picture list --sync--> rows --fetch--> scores --cut out--> mask + cut-out --preselect--> chosen

A real studio photo comes first; a picture an AI made comes last, is only marked, and is never used until a person
accepts it (services/questions.py).

Everything here can be run again at any time. A picture is downloaded once, a cut-out is made once, and a choice or a
mask made by a person is never replaced by the dashboard.
"""

from __future__ import annotations

import hashlib
import io
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
import numpy as np
from PIL import Image
from scipy import ndimage
from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout, images, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import ProductPicture
from naqshkaar_dashboard.services import history, questions
from naqshkaar_dashboard.services.jobs import JobError, category_slug, get_product, product_of
from naqshkaar_dashboard.services.questions import Question
from naqshkaar_dashboard.storage import Storage

NOTE_TEXT = {
    "nothing_found": "The cut-out is empty.",
    "other_things_removed": "Other things in the picture were left out; one is nearly as big as the product.",
    "holes_filled": "Parts that looked like background were filled in (glass, a mirror or a pale panel?).",
    "touches_the_edge": "The product runs out of the picture: it may not be whole.",
    "very_small": "The product is very small in the picture.",
    "hidden_part": "Part of it is hidden in the photo: that side of the model is guessed.",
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


def too_small(p: ProductPicture) -> bool:
    """Below the bar; a size nobody has measured yet is not."""
    return bool(p.width_px and p.height_px) and min(p.width_px, p.height_px) < get_settings().picture_min_px


def _measured(p: ProductPicture) -> bool:
    return bool((p.scores or {}).get("measured"))


def worth(p: ProductPicture, asked: list[Question]) -> tuple:
    """What kind of picture it is, the best kind first: a real photo of this product only, large, in a studio, without
    sizes drawn on it. Pictures the store removed come last."""
    codes = {q.code for q in asked}
    return not p.listed or p.mark == "not_this", bool(p.error), "ai" in codes, "shared" in codes, too_small(p), "scene" in codes, _measured(p)


def best_first(p: ProductPicture, asked: list[Question]) -> tuple:
    """Scores this close say nothing; then the store's own order does: it shows the front before the back."""
    return *worth(p, asked), -round((p.score or 0.0) / 6), p.position, p.id


def in_order(rows: list[ProductPicture], asked: dict[int, list[Question]]) -> list[ProductPicture]:
    return sorted(rows, key=lambda p: best_first(p, asked.get(p.id, [])))


def all_of(db: Session, product_id: int) -> list[ProductPicture]:
    rows = list(db.scalars(select(ProductPicture).where(ProductPicture.product_id == product_id)))
    return in_order(rows, questions.of(db, rows))


def to_fetch(rows: list[ProductPicture]) -> list[ProductPicture]:
    """The pictures that can be used, by what is known before downloading: real and large ones. Only when there are
    none, the next best: a person has to look at something."""
    listed = [p for p in rows if p.listed and p.mark != "not_this"]
    real = [p for p in listed if not p.ai_mark]
    large = [p for p in real if not too_small(p)]
    return (large or real or listed)[: get_settings().pictures_per_product]


def chosen(db: Session, product_id: int, piece: str | None = None) -> ProductPicture | None:
    return db.scalar(
        select(ProductPicture).where(ProductPicture.product_id == product_id, ProductPicture.chosen,
                                     ProductPicture.piece.is_not_distinct_from(piece))
    )  # fmt: skip


def sync(db: Session, product_id: int) -> list[ProductPicture]:
    """One row per picture on the product's page. A picture that left the page is kept, marked as not listed."""
    everything = select(ProductPicture).where(ProductPicture.product_id == product_id).execution_options(include_deleted=True)
    rows = {p.source_url: p for p in db.scalars(everything)}  # one in the bin too: it is not fetched again
    listed = db.execute(
        select(scraper.product_images)
        .where(scraper.product_images.c.product_id == product_id)
        .order_by(scraper.product_images.c.position)
    ).all()
    for row in listed:
        url = row.source_url
        picture = rows.get(url)
        if picture is None:
            picture = rows[url] = ProductPicture(
                product_id=product_id, source_url=url, scores={}, cutout_meta={}, chosen=False, confirmed={}
            )
            db.add(picture)
        if picture.deleted_at is not None:
            continue
        if "order" not in (picture.confirmed or {}):
            picture.position = row.position
        picture.listed = True
        picture.ai_mark = "named" if (picture.scores or {}).get("file_says_ai") else row.ai_mark
        if not picture.stored_path:
            picture.width_px, picture.height_px = row.width_px, row.height_px  # as the store states it
    on_page = {row.source_url for row in listed}
    for url, picture in rows.items():
        if url not in on_page and picture.origin == "store":
            picture.listed = False
    db.flush()
    return all_of(db, product_id)


def _keeps_all(product, picture: ProductPicture) -> bool:
    """Do all pieces in the picture belong to the product? Not when a person said it shows the main piece only."""
    answer = ((picture.confirmed or {}).get("set") or {}).get("answer")
    return questions.count_pieces(product) > 1 and answer != "main_part"


def fetch(db: Session, storage: Storage, shop: PictureShop, picture: ProductPicture) -> bool:
    """Download and judge one picture. False when it was already there. An error is kept on the picture only when it
    is the picture's own; TryLater and StoreRefused say nothing about it."""
    if picture.stored_path and storage.exists(picture.stored_path):
        if "measured" not in (picture.scores or {}):  # judged before drawn sizes were looked for
            found = cutout.judge(original(storage, picture))["measured"]
            picture.scores = {**(picture.scores or {}), "measured": found}
        return False
    twin = db.scalar(
        select(ProductPicture).where(ProductPicture.source_url == picture.source_url, ProductPicture.id != picture.id,
                                     ProductPicture.stored_path.is_not(None)).limit(1)
    )  # fmt: skip
    if twin is not None and storage.exists(twin.stored_path):  # another colour's page shows it too: do not ask twice
        data = storage.path(twin.stored_path).read_bytes()
        _judged_file(storage, picture, data, cutout.open_picture(data))
        return True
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
    _judged_file(storage, picture, data, img)
    return True


def _judged_file(storage: Storage, picture: ProductPicture, data: bytes, img: Image.Image) -> None:
    digest = hashlib.sha256(data).hexdigest()
    picture.sha256, picture.stored_path = digest, f"pictures/{digest}"
    if not storage.exists(picture.stored_path):
        storage.write(picture.stored_path, data)
    picture.width_px, picture.height_px = img.size
    picture.error = None
    picture.scores = cutout.judge(img)
    picture.score = picture.scores["total"]
    if cutout.says_ai(data):
        picture.scores = {**picture.scores, "file_says_ai": 1.0}
        picture.ai_mark = "named"


def original(storage: Storage, picture: ProductPicture) -> Image.Image:
    if not picture.stored_path or not storage.exists(picture.stored_path):
        raise JobError("This picture has not been downloaded yet", 409)
    return cutout.open_picture(storage.path(picture.stored_path).read_bytes())


def _store_cutout(db: Session, storage: Storage, picture: ProductPicture, img: Image.Image, mask: Image.Image,
                  meta: dict) -> None:  # fmt: skip
    product = product_of(db, picture)
    rgba = cutout.compose(img, mask)
    mask_png = cutout.png(mask)
    # content-addressed: an earlier version a job used stays exactly as it was
    picture.mask_path = f"masks/{hashlib.sha256(mask_png).hexdigest()}.png"
    picture.cutout_path = f"cutouts/{hashlib.sha256(rgba).hexdigest()}.png"
    storage.write(picture.mask_path, mask_png)
    storage.write(picture.cutout_path, rgba)
    picture.cutout_meta = {**meta, "made_at": datetime.now(UTC).isoformat()}
    said = {k: v for k, v in (picture.scores or {}).items() if k == "file_says_ai"}
    picture.scores = cutout.judge(img, mask, is_set=_keeps_all(product, picture)) | said
    picture.score = picture.scores["total"]


def cut_out(db: Session, storage: Storage, remover: cutout.Remover, pictures: list[ProductPicture]) -> int:
    """Make the missing cut-outs of `pictures`. A store picture that is already transparent is used as it is. A photo of a
    set, taken for one of its pieces, is never cut out by itself: the remover would keep every piece in it."""
    todo: list[tuple[ProductPicture, Image.Image]] = []
    for picture in pictures:
        if picture.cutout_path and storage.exists(picture.cutout_path):
            continue
        if not picture.stored_path or picture.origin == "set":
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
    product = product_of(db, picture)
    if mask.size != img.size:  # a picture turned upright by its EXIF data
        mask = mask.resize(img.size)
    mask, notes = cutout.clean_mask(mask, category_slug(db, product["category_id"]), is_set=_keeps_all(product, picture))
    try:
        _store_cutout(db, storage, picture, img, mask, {"made_by": made_by, "licence": licence, "notes": notes})
    except cutout.PictureError as exc:
        picture.error, picture.score = str(exc), 0.0


def preselect(db: Session, product_id: int) -> ProductPicture | None:
    """Choose the best picture, unless a person has chosen one that still exists. A picture an AI made is chosen only
    when the product has no other, and then it waits for a person."""
    rows = list(db.scalars(select(ProductPicture).where(ProductPicture.product_id == product_id, ProductPicture.piece.is_(None))))
    asked = questions.of(db, rows)
    rows = in_order(rows, asked)
    now = next((p for p in rows if p.chosen), None)
    if now is not None and now.chosen_by:
        return now
    usable = [p for p in rows if p.listed and p.stored_path and not p.error and p.mark != "not_this"]
    kind = worth(usable[0], asked[usable[0].id]) if usable else None
    same = [p for p in usable if worth(p, asked[p.id]) == kind]  # only as good a kind: a cut-out alone is no reason
    # one whose cut-out is good, else one nobody has cut out yet: a cut-off sofa is no reason to stop looking
    best = next((p for p in same if p.cutout_path and not _bad_cutout(p)), None)
    best = best or next((p for p in same if not p.cutout_path), usable[0] if usable else None)
    if best is not None and best is not now:
        set_chosen(db, best, None)
    return best


def next_of_a_piece(db: Session, product_id: int, piece: str) -> ProductPicture | None:
    """The chosen picture of a piece is gone: the best of its others, when there is one."""
    rows = [p for p in all_of(db, product_id) if p.piece == piece and p.stored_path and not p.error and p.mark != "not_this"]
    best = next((p for p in rows if p.cutout_path), rows[0] if rows else None)
    if best is not None:
        set_chosen(db, best, None)
    return best


def _bad_cutout(picture: ProductPicture) -> bool:
    return not picture.accepted_by and any(n.get("look") for n in (picture.cutout_meta or {}).get("notes", []))


def set_chosen(db: Session, picture: ProductPicture, by: str | None) -> None:
    for other in db.scalars(
        select(ProductPicture).where(ProductPicture.product_id == picture.product_id, ProductPicture.chosen,
                                     ProductPicture.piece.is_not_distinct_from(picture.piece))
    ):  # fmt: skip
        other.chosen = False
    db.flush()  # one chosen picture per product (and per piece) is a unique index: clear the old one first
    picture.chosen, picture.chosen_by = True, by
    db.flush()


def choose(db: Session, picture: ProductPicture, by: str) -> None:
    if picture.error or not picture.stored_path:
        raise JobError("This picture could not be used: " + (picture.error or "not downloaded yet"), 409)
    if picture.mark == "not_this":
        picture.mark = None  # chosen after all
    set_chosen(db, picture, by)


def set_order(db: Session, product_id: int, picture_ids: list[int], by: str) -> None:
    """The order a person wants to see them in. It must name every picture once."""
    rows = {p.id: p for p in db.scalars(select(ProductPicture).where(ProductPicture.product_id == product_id))}
    if sorted(picture_ids) != sorted(rows):
        raise JobError("The pictures changed meanwhile: load the page again", 409)
    for n, picture_id in enumerate(picture_ids):
        rows[picture_id].position = n
        rows[picture_id].confirmed = {**(rows[picture_id].confirmed or {}), "order": {"by": by}}
    db.flush()
    history.note(db, by, "picture_moved", product_id=product_id, after=picture_ids)


def mark(db: Session, picture: ProductPicture, what: str | None, by: str) -> None:
    """main: models are made from it and the app shows it. side: another side of the same product. not_this: something
    else, never used again. None: nothing is known."""
    before = "main" if picture.chosen else picture.mark
    if what == "main":
        picture.mark = None
        choose(db, picture, by)
    else:
        picture.mark = what
        if picture.chosen:
            picture.chosen, picture.chosen_by = False, None
            db.flush()
            if what is not None and picture.piece is None:
                preselect(db, picture.product_id)
    history.note(db, by, "picture_marked", product_id=picture.product_id, ref=picture.id, before=before, after=what)


def accept(db: Session, picture: ProductPicture, by: str, *, set_answer: str | None = None) -> None:
    """A person looked at the picture and its cut-out: they are right, and so is the answer to every open question."""
    if not picture.cutout_path:
        raise JobError("There is no cut-out yet", 409)
    asked = questions.of(db, [picture])[picture.id]
    answers = {q.code: {"by": by} for q in questions.open_ones(asked)}
    if "set" in answers or (set_answer and any(q.code == "set" for q in asked)):
        if set_answer not in questions.SET_ANSWERS:
            raise JobError("It is a set: say whether the picture shows only the main piece, or the size covers the whole set", 409)
        product = get_product(db, picture.product_id)
        size = [str(product[k]) for k in ("width_cm", "depth_cm", "height_cm")]
        answers["set"] = {"by": by, "answer": set_answer, "size": size}
    if "shared" in answers:
        taken = _shown_already(db, picture)
        if taken:
            raise JobError(f"A person said already that this picture shows “{taken}”", 409)
    picture.confirmed = {**(picture.confirmed or {}), **answers}
    picture.accepted_by = by


def _shown_already(db: Session, picture: ProductPicture) -> str | None:
    """The other colour or size of the same line this very file was confirmed for."""
    mine = get_product(db, picture.product_id)
    for other in db.scalars(select(ProductPicture).where(ProductPicture.sha256 == picture.sha256)):
        if other.product_id == picture.product_id or not (other.confirmed or {}).get("shared"):
            continue
        product = get_product(db, other.product_id)
        if mine["line_id"] and product["line_id"] == mine["line_id"]:
            return product["title"]
    return None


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
    notes = []
    if picture.piece is not None and _partly_hidden(db, storage, picture, mask):
        notes.append({"code": "hidden_part", "look": False})  # said on its model; no reason to wait
    try:
        _store_cutout(db, storage, picture, img.convert("RGB"), mask, {**meta, "edited_by": by, "notes": notes})
    except cutout.PictureError as exc:
        raise JobError(str(exc)) from exc
    picture.accepted_by = by


HIDDEN_EDGE = 0.12  # so much of a piece's outline runs along another piece: something stands in front of it, or touches it


def _partly_hidden(db: Session, storage: Storage, picture: ProductPicture, mask: Image.Image) -> bool:
    """Does the outline of a piece run along the rest of the set? Looked up in the set's own cut-out of the same photo."""
    whole = db.scalars(select(ProductPicture).where(
        ProductPicture.product_id == picture.product_id, ProductPicture.sha256 == picture.sha256,
        ProductPicture.id != picture.id, ProductPicture.mask_path.is_not(None))).all()  # fmt: skip
    small = (512, max(1, round(512 * mask.height / mask.width)))
    mine = np.asarray(mask.convert("L").resize(small, Image.Resampling.BILINEAR)) > 127
    edge = ndimage.binary_dilation(mine, iterations=1) & ~mine
    if not edge.any():
        return False
    for other in whole:
        if not storage.exists(other.mask_path):
            continue
        with Image.open(storage.path(other.mask_path)) as opened:
            rest = np.asarray(opened.convert("L").resize(small, Image.Resampling.BILINEAR)) > 127
        rest &= ~ndimage.binary_dilation(mine, iterations=2)
        near = ndimage.binary_dilation(rest, iterations=4) & edge
        if near.sum() > HIDDEN_EDGE * edge.sum():
            return True
    return False


def problems(picture: ProductPicture | None, asked: Sequence[Question] = ()) -> list[str]:
    """Why a person should look at this picture before a model is made from it (empty: go ahead). `asked`: the questions
    about it. A corrected outline answers none of them."""
    if picture is None:
        return ["No picture can be used."]
    if picture.error:
        return [picture.error]
    return [*waits(picture), *(q.text for q in questions.open_ones(asked))]


def waits(picture: ProductPicture) -> list[str]:
    """What is wrong with the picture itself or its cut-out. The automatic run waits for a person then: GPU time is
    dear. The questions about it (made by an AI, a room, a set) are no reason to wait: they are written on the model."""
    if picture.error:
        return [picture.error]
    if picture.accepted_by:
        return []
    found = [] if picture.cutout_path else ["No cut-out yet."]
    found += [NOTE_TEXT[n["code"]] for n in picture.cutout_meta.get("notes", []) if n.get("look")]
    if (picture.scores or {}).get("drawing"):
        found.append("It looks like a drawing, not a photo.")
    if _measured(picture):
        found.append("Sizes seem to be drawn on the picture.")
    if min(picture.width_px or 0, picture.height_px or 0) < get_settings().picture_min_px:  # measured by now
        found.append(f"The picture is small ({picture.width_px} x {picture.height_px} px).")
    return found
