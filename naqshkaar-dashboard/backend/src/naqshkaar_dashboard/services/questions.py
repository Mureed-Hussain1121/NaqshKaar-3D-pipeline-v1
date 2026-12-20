"""What only a person can say about a picture before a model is made from it.

    ai      an AI made it: it may show something nobody sells
    shared  another colour, size or set shows the same file: which one is it?
    scene   a room, not a plain background: is it a real photo, and is the product whole?
    set     the product has several pieces, but its size is only the main piece's

A question is asked until a person answers it (`pictures.accept`). While one is open the picture is not used: no job is
queued from it and it is not published as the product's photo. The picture itself is never changed.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import scraper
from naqshkaar_dashboard.models import ProductPicture

SET_ANSWERS = {
    "main_part": "the picture shows only the main piece",
    "whole_set": "the size covers the whole set",
}
PLAIN_ENOUGH = 0.5  # this much of the picture's edge is one colour: a studio, not a room
SAME_SIZE = 0.05  # sizes closer than this are the same product

_CDN = re.compile(r"/(?:cdn/shop|s/files/(?:\d+/)+)/?((?:files|products)/[^?#]+)")


@dataclass(frozen=True)
class Question:
    code: str
    text: str
    answered: bool = False


def same_file(url: str) -> str:
    """The picture's file, whatever address and version the store serves it under."""
    path = url.split("?", 1)[0]
    found = _CDN.search(path)
    return found.group(1) if found else path


def count_pieces(product: Any) -> int:
    parts = product["components"] or []
    return sum(int(p.get("quantity") or 1) for p in parts) if isinstance(parts, list) else 0


def _size(product: Any) -> list[str]:
    return [str(product[k]) for k in ("width_cm", "depth_cm", "height_cm")]


def _set_question(product: Any, confirmed: dict[str, Any]) -> Question | None:
    if count_pieces(product) < 2:
        return None
    answer = confirmed.get("set") or {}
    done = answer.get("answer") == "main_part" or (
        answer.get("answer") == "whole_set" and answer.get("size") == _size(product)  # the size they looked at
    )
    main = (product["components"][0] or {}).get("name") or "main piece"
    return Question("set", f"It is a set of {count_pieces(product)} pieces, but the size is only that of the {main}.", done)


def _differs(a: Any, b: Any) -> bool:
    for key in ("width_cm", "depth_cm", "height_cm"):
        x, y = a[key], b[key]
        if x is None or y is None:
            return True
        if abs(x - y) > SAME_SIZE * float(max(x, y)):
            return True
    return False


def _is_set(product: Any) -> bool:
    return count_pieces(product) > 1 or "set_parts_missing" in (product["review_reasons"] or [])


def of(db: Session, rows: Iterable[ProductPicture]) -> dict[int, list[Question]]:
    """The questions about each picture (by its id), answered ones too."""
    rows = list(rows)
    if not rows:
        return {}
    c = scraper.products.c
    products = {
        p["id"]: p
        for p in db.execute(
            select(c.id, c.title, c.line_id, c.variant_label, c.width_cm, c.depth_cm, c.height_cm, c.components,
                   c.review_reasons, c.is_active)
        ).mappings()
    }  # fmt: skip
    i = scraper.product_images.c
    shown: dict[str, dict[int, int]] = defaultdict(dict)  # file -> {product: place on its page}
    for product_id, url, position in db.execute(select(i.product_id, i.source_url, i.position)):
        shown[same_file(url)].setdefault(product_id, position or 0)
    pp = ProductPicture
    content: dict[str, set[int]] = defaultdict(set)  # the same file under another name
    answers: dict[str, list[int]] = defaultdict(list)  # file -> products a person said it shows
    for product_id, sha, confirmed, listed in db.execute(
        select(pp.product_id, pp.sha256, pp.confirmed, pp.listed).where(pp.sha256.is_not(None))
    ):
        if listed:
            content[sha].add(product_id)
        if (confirmed or {}).get("shared"):
            answers[sha].append(product_id)

    out: dict[int, list[Question]] = {}
    for picture in rows:
        me = products.get(picture.product_id)
        confirmed = picture.confirmed or {}
        asked: list[Question] = []
        if picture.ai_mark:
            why = "its file says so" if picture.ai_mark == "named" else "its exact size is one ChatGPT makes"
            sure = "An AI made this picture" if picture.ai_mark == "named" else "An AI probably made this picture"
            asked.append(Question("ai", f"{sure} ({why}). Is it really this product?", "ai" in confirmed))
        others = set(shown.get(same_file(picture.source_url), {})) | content.get(picture.sha256 or "", set())
        twins = [
            t for product_id in sorted(others - {picture.product_id})
            if me is not None and (t := products.get(product_id)) is not None and t["is_active"]
            and _another(me, t, first=shown.get(same_file(picture.source_url), {}).get(product_id) == 0)
        ]  # fmt: skip
        if twins:
            names = ", ".join(f"“{t['title']}”" for t in twins[:3]) + (" and others" if len(twins) > 3 else "")
            taken = [products[x]["title"] for x in answers.get(picture.sha256 or "", []) if x != picture.product_id]
            text = f"The same picture is shown for {names}. Which one does it show?"
            if taken:
                text += f" A person said: “{taken[0]}”."
            asked.append(Question("shared", text, "shared" in confirmed))
        plain = (picture.scores or {}).get("plain")
        if plain is not None and plain < PLAIN_ENOUGH:
            asked.append(Question("scene", "It shows a room, not a plain background: is it a real photo of the whole product?",
                                  "scene" in confirmed))  # fmt: skip
        several = _set_question(me, confirmed) if me is not None else None
        if several:
            asked.append(several)
        out[picture.id] = asked
    return out


def _another(me: Any, twin: Any, *, first: bool) -> bool:
    """Could the picture show the twin instead? Yes for another colour or size of the line, for a product of another
    size, and for a set that leads its page with it (a bed's picture that shows the two tables as well)."""
    if me["line_id"] and me["line_id"] == twin["line_id"]:
        return True
    return _differs(me, twin) or (first and _is_set(twin) and not _is_set(me))


def open_ones(questions: Iterable[Question]) -> list[Question]:
    return [q for q in questions if not q.answered]


def set_is_settled(db: Session, product: Any, picture: ProductPicture | None = None) -> bool:
    """May a model be made of this product, as far as its pieces go? `picture`: the one it is made from."""
    if count_pieces(product) < 2:
        return True
    rows = [picture] if picture is not None else db.scalars(
        select(ProductPicture).where(ProductPicture.product_id == product["id"])
    ).all()  # fmt: skip
    for row in rows:
        question = _set_question(product, row.confirmed or {})
        answer = ((row.confirmed or {}).get("set") or {}).get("answer")
        if question is not None and question.answered and (picture is not None or answer == "whole_set"):
            return True
    return False


SET_REFUSED = (
    "A set of several pieces: the picture shows all of them, but the size is only the main piece's. Say on the review page "
    "that the picture shows only the main piece, or that the size covers the whole set."
)
