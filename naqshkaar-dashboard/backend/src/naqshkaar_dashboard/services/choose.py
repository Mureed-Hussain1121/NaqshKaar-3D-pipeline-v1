"""The final list of products to model, from the scraper's candidates (`catalogue targets --candidates`).

The scraper knows sizes and prices; here the pictures have been looked at. A product gets a place only when nothing about
it waits for a person: a real, large photo that shows this one product, and a size. Then, in this order:

  1. one product for each kind of the calibration set, so that the first GPU day has all eight;
  2. what a group asks for (`at_least`: some beds that are no king beds);
  3. the best pictures, taken in turn from the cheap, the middle and the dear third of the group.

Never two of one line, the same photo twice, or the same model under two names. Too few good ones: a shorter list.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from PIL import Image
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout
from naqshkaar_dashboard.db import session_scope
from naqshkaar_dashboard.models import ProductPicture
from naqshkaar_dashboard.services import flow, pictures, questions
from naqshkaar_dashboard.storage import Storage

NO_CUTOUT = "No cut-out yet."
SAME_PHOTO_BITS = 8  # of 256: the same photo saved again, not only a similar shape


@dataclass
class Candidate:
    facts: flow.Facts
    group: str
    picture: ProductPicture | None
    why_not: list[str]  # empty: it may have a place
    look: np.ndarray | None = None  # what the photo looks like, in 256 bits

    @property
    def id(self) -> int:
        return self.facts.product["id"]

    @property
    def title(self) -> str:
        return self.facts.product["title"]

    @property
    def price(self) -> float:
        return float(self.facts.product["price"] or 0)

    @property
    def quality(self) -> tuple:
        p = self.picture
        return (p.score or 0.0, min(p.width_px or 0, p.height_px or 0), -self.id) if p else (0.0, 0, -self.id)

    @property
    def family(self) -> tuple:
        """The model's name: "Savior 2-Door Wardrobe" and "Savior 3-Door Wardrobe" are one family."""
        word = re.findall(r"[^\W\d_]+", self.title.casefold())
        return self.facts.product["store_id"], word[0] if word else "", self.facts.category


@dataclass
class Group:
    name: str
    count: int
    at_least: dict[str, Any] | None
    candidates: list[Candidate] = field(default_factory=list)
    picked: list[Candidate] = field(default_factory=list)

    @property
    def room(self) -> bool:
        return len(self.picked) < self.count


@dataclass
class Choice:
    groups: list[Group]
    kinds: dict[str, Candidate | None] = field(default_factory=dict)  # the calibration set

    @property
    def picked(self) -> list[Candidate]:
        return [c for g in self.groups for c in g.picked]


def read_offer(data: Any) -> list[dict[str, Any]]:
    """The scraper's file, checked."""
    try:
        if data["version"] != 1:
            raise ValueError
        return [
            {"name": str(g["name"]), "count": int(g["count"]), "at_least": g.get("at_least"),
             "ids": [int(c["id"]) for c in g["candidates"]]}
            for g in data["groups"]
        ]  # fmt: skip
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("This is not a file written by `catalogue targets --candidates`") from exc


def read_left_out(text: str) -> dict[int, str]:
    """What a person saw in the pictures: one `id reason` a line, `#` starts a remark."""
    out: dict[int, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        number, _, reason = line.strip().partition(" ")
        if not number.isdigit() or not reason.strip():
            raise ValueError(f"Not an id and a reason: {line.strip()!r}")
        out[int(number)] = reason.strip()
    return out


def photo_bits(img: Image.Image) -> np.ndarray:
    """Is each of 16 x 16 places brighter than its right neighbour? Equal for one photo in two sizes."""
    small = np.asarray(img.convert("L").resize((17, 16), Image.Resampling.BILINEAR), dtype=int)
    return (small[:, 1:] > small[:, :-1]).ravel()


def _why_not(f: flow.Facts, chosen: ProductPicture | None) -> list[str]:
    out = [i.message for i in f.issues]
    if f.product["in_stock"] is False:
        out.append("Sold out.")
    return out + [p for p in f.problems(chosen) if p != NO_CUTOUT]


def load(db: Session, storage: Storage, offer: list[dict[str, Any]], left_out: dict[int, str] | None = None) -> Choice:
    groups = []
    for g in offer:
        group = Group(g["name"], g["count"], g["at_least"])
        for f in flow.load(db, g["ids"]):
            chosen = next((p for p in f.pictures if p.chosen), None)
            seen = (left_out or {}).get(f.product["id"])
            candidate = Candidate(f, group.name, chosen, ([f"Seen by eye: {seen}"] if seen else []) + _why_not(f, chosen))
            if not candidate.why_not and chosen is not None and chosen.stored_path:
                with Image.open(storage.path(chosen.stored_path)) as img:
                    img.draft("L", (256, 256))
                    candidate.look = photo_bits(img)
            group.candidates.append(candidate)
        groups.append(group)
    return Choice(groups)


def same_product(a: Candidate, b: Candidate) -> bool:
    p, q = a.facts.product, b.facts.product
    if p["line_id"] and p["line_id"] == q["line_id"]:
        return True
    if a.picture is not None and b.picture is not None and a.picture.sha256 and a.picture.sha256 == b.picture.sha256:
        return True
    if a.look is not None and b.look is not None and int((a.look != b.look).sum()) <= SAME_PHOTO_BITS:
        return True
    sizes = [(float(p[k]), float(q[k])) for k in ("width_cm", "depth_cm", "height_cm") if p[k] and q[k]]
    return a.family == b.family and all(abs(x - y) <= 0.1 * max(x, y) for x, y in sizes)


def pick(choice: Choice) -> Choice:
    """Fill the groups. Looks only at what `load` found, so it can be run again after more was learned."""
    taken: list[Candidate] = []
    for g in choice.groups:
        g.picked = []

    def free(g: Group, *, new_family: bool = True) -> list[Candidate]:
        families = {c.family for c in g.picked}
        left = [c for c in g.candidates if not c.why_not and not any(c is t or same_product(c, t) for t in taken)]
        return [c for c in left if c.family not in families] if new_family else left

    def take(g: Group, c: Candidate) -> None:
        g.picked.append(c)
        taken.append(c)

    # 1. the calibration kinds, the one with the fewest candidates first
    fitting = {
        kind[0]: [(g, c) for g in choice.groups for c in g.candidates if not c.why_not and flow.fits(kind, c.facts)]
        for kind in flow.CALIBRATION
    }
    choice.kinds = dict.fromkeys(fitting)
    for name in sorted(fitting, key=lambda n: len(fitting[n])):
        options = [(g, c) for g, c in fitting[name] if g.room and c in free(g)]
        if options:
            g, c = max(options, key=lambda x: x[1].quality)
            choice.kinds[name] = c
            take(g, c)
    for g in choice.groups:
        # 2. what the group asks for
        if g.at_least:
            others = set(g.at_least["other_than"])
            while g.room and sum(c.facts.category not in others for c in g.picked) < int(g.at_least["count"]):
                options = [c for c in free(g) if c.facts.category not in others]
                if not options:
                    break
                take(g, max(options, key=lambda c: c.quality))
        # 3. the best pictures over all prices
        good = sorted((c for c in g.candidates if not c.why_not), key=lambda c: (c.price, c.id))
        third = {c.id: 3 * n // len(good) for n, c in enumerate(good)}
        for new_family in (True, False):
            while g.room:
                options = free(g, new_family=new_family)
                if not options:
                    break
                have = Counter(third[c.id] for c in g.picked)
                least = min(have[third[c.id]] for c in options)
                take(g, max((c for c in options if have[third[c.id]] == least), key=lambda c: c.quality))
        g.picked.sort(key=lambda c: (c.price, c.id))
    return choice


def prepare(engine: Engine, storage: Storage, shop: pictures.PictureShop, ids: list[int],
            say: Callable[[str], None] = lambda line: None) -> list[str]:  # fmt: skip
    """Download and judge every usable picture of the candidates. Can be stopped and started again."""
    problems: list[str] = []
    for n, product_id in enumerate(ids, 1):
        with session_scope(engine) as db:
            rows = [p.id for p in pictures.to_fetch(pictures.sync(db, product_id))]
        fetched = 0
        for picture_id in rows:
            with session_scope(engine) as db:
                try:
                    fetched += pictures.fetch(db, storage, shop, db.get(ProductPicture, picture_id))
                except (pictures.StoreRefused, pictures.TryLater) as exc:
                    if str(exc) not in problems:
                        problems.append(str(exc))
        with session_scope(engine) as db:
            pictures.preselect(db, product_id)
        if fetched:
            say(f"[{n}/{len(ids)}] product {product_id}: {fetched} picture(s) judged")
    return problems


def choose(engine: Engine, storage: Storage, remover: cutout.Remover | None, offer: list[dict[str, Any]],
           say: Callable[[str], None] = lambda line: None, left_out: dict[int, str] | None = None) -> tuple[list[int], str]:  # fmt: skip
    """Pick, cut out what was picked, and pick again when a cut-out shows that a picture will not do. Returns the ids
    and the report."""
    while True:
        with session_scope(engine) as db:
            choice = pick(load(db, storage, offer, left_out))
            todo = [c.id for c in choice.picked if not c.picture.cutout_path]
            ids = [c.id for c in choice.picked]
            report = render(choice)
        if not todo or remover is None:
            return ids, report
        for n, product_id in enumerate(todo, 1):
            with session_scope(engine) as db:
                made = pictures.cut_out(db, storage, remover, [pictures.chosen(db, product_id)])
                pictures.preselect(db, product_id)
            say(f"[{n}/{len(todo)}] product {product_id}: {made} cut-out(s) made")


def origin(candidate: Candidate) -> str:
    """Where the chosen picture comes from, in words for the list."""
    p = candidate.picture
    if p.ai_mark:
        return "AI picture, accepted by a person"
    room = (p.scores or {}).get("plain", 1.0) < questions.PLAIN_ENOUGH
    return "photo in a room, accepted by a person" if room else "studio photo"


def render(choice: Choice) -> str:
    count, wanted = len(choice.picked), sum(g.count for g in choice.groups)
    out = ["# The products to model", "", f"{count} of {wanted} places filled.", ""]
    for g in choice.groups:
        short = f" ({g.count - len(g.picked)} short)" if g.room else ""
        out += [f"## {g.name}: {len(g.picked)} of {g.count}{short}", ""]
        if g.picked:
            out += ["| id | product | category | W x D x H (cm) | price (PKR) | picture |", "|---|---|---|---|---|---|"]
        for c in g.picked:
            p = c.facts.product
            out.append(f"| {c.id} | {c.title.replace('|', '/')} | {c.facts.category} | {p['width_cm']} x {p['depth_cm']} x "
                       f"{p['height_cm']} | {c.price:,.0f} | {origin(c)}, {min(c.picture.width_px, c.picture.height_px)} px |")  # fmt: skip
        picked = {c.id for c in g.picked}
        spare = [c for c in g.candidates if not c.why_not and c.id not in picked]
        held = [c for c in g.candidates if c.why_not]
        if spare:
            out += ["", "Good, but not needed: " + ", ".join(f"#{c.id} {c.title}" for c in spare) + "."]
        if held:
            out += ["", "Held for a person:"] + [f"- #{c.id} {c.title}: {' '.join(c.why_not)}" for c in held]
        out.append("")
    out += ["## Calibration set", ""]
    out += [f"- {kind}: " + (f"#{c.id} {c.title}" if c else "none of the good products is of this kind")
            for kind, c in choice.kinds.items()]  # fmt: skip
    return "\n".join(out) + "\n"
