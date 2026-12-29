"""The pieces of a set: how they are named, which one is the main piece, and how the app places them. Pure.

A set ("King bed & 2 side tables") has a list of `components` (contract/catalogue-product/v1): kinds of pieces, each with its
own size and how many of it there are. The product's own size and model are those of the MAIN piece, the largest one (by
width x depth x height, as the scraper counts it).
Every other kind of piece has a key made from its name. Pictures, jobs and models of that piece carry the key in their
column `piece`; there it is NULL for the product itself.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

SIZE = ("width", "depth", "height")

Component = Mapping[str, Any]


def keyed(components: Any) -> list[tuple[str, dict[str, Any]]]:
    """Every kind of piece with its key: its name in small letters, numbered when two have the same name."""
    out: list[tuple[str, dict[str, Any]]] = []
    seen: dict[str, int] = {}
    for part in components if isinstance(components, list) else []:
        if not isinstance(part, dict):
            continue
        name = " ".join(str(part.get("name") or "piece").casefold().split())[:80]
        seen[name] = seen.get(name, 0) + 1
        out.append((name if seen[name] == 1 else f"{name} #{seen[name]}", part))
    return out


def size_cm(part: Component) -> tuple[Decimal, Decimal, Decimal] | None:
    """Width, depth and height, or None when one is missing."""
    try:
        found = tuple(Decimal(str(part[k])) for k in SIZE)
    except (KeyError, ArithmeticError, ValueError):
        return None
    return found if all(v.is_finite() and v > 0 for v in found) else None  # type: ignore[return-value]


def main_place(components: Any) -> int | None:
    """Which piece the product's own size and model stand for: the largest. The first one while no piece has a size."""
    known = [(n, s) for n, (_, part) in enumerate(keyed(components)) if (s := size_cm(part)) is not None]
    if not known:
        return 0 if keyed(components) else None
    return max(known, key=lambda k: (k[1][0] * k[1][1] * k[1][2], -k[0]))[0]


def others(components: Any) -> dict[str, dict[str, Any]]:
    """The pieces beside the main one, by key."""
    main = main_place(components)
    return {key: part for n, (key, part) in enumerate(keyed(components)) if n != main}


def is_set(product: Mapping[str, Any]) -> bool:
    return how_many(product) > 1


def how_many(product: Mapping[str, Any]) -> int:
    return sum(int(part.get("quantity") or 1) for _, part in keyed(product["components"]))


def as_product(product: Mapping[str, Any], key: str, category_id: int | None) -> dict[str, Any] | None:
    """One piece, seen as a product of its own: everything that makes, checks or fits a model works on this. None when
    the set has no such piece (any more)."""
    part = others(product["components"]).get(key)
    if part is None:
        return None
    size = size_cm(part) or (None, None, None)
    return {
        **product, "title": f"{product['title']}: {part['name']}", "category_id": category_id, "components": None,
        "width_cm": size[0], "depth_cm": size[1], "height_cm": size[2], "review_reasons": [],
        "dimension_source": "manual" if part.get("size_source") == "person" else "store",
        "dimension_confidence": "high",
    }  # fmt: skip


def slug(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", key.casefold()).strip("-")[:40].strip("-") or "piece"


# ------------------------------------------------------------------------------ as the app places a set
#
# The same rule as `pack_parts` in the app (backend/app/domain/set_parts.py) and `packParts` in its editor. The review page
# shows a set the way a person will see it. tests/test_parts.py checks it against the app's own fixture.

Piece = tuple[str, str, float, float]  # category, name, width, depth
Spot = tuple[float, float, float]  # x, y, turn in degrees; +y is the back, a front faces -y

_FAMILY = {
    **dict.fromkeys(("bed_single", "bed_double", "bed_king", "bed_bunk"), "bed"),
    **dict.fromkeys(("sofa_set_l_corner", "sofa_cum_bed"), "sofa"),
    **dict.fromkeys(("dining_table_4", "dining_table_6", "dining_table_8"), "dining_table"),
    "computer_table": "desk",
}  # fmt: skip
_TABLES = frozenset({"dining_table", "coffee_table", "desk", "study_table"})
_SEATS = frozenset({"chair", "study_chair", "stool"})
_BESIDE = frozenset({"nightstand", "side_table"})
_SOFAS = frozenset({"sofa", "armchair"})
_FOOT = re.compile(r"\b(bench|ottoman|pouff?e?|stool)\b", re.IGNORECASE)
GAP_M = 0.05
# as the app: the spaces its check asks for (0.45, 0.60 and 0.90 m) and 2 cm more
LEGROOM_M = 0.47
FOOT_ROOM_M = 0.62
WAY_IN_M = 0.92


def family(category: str) -> str:
    return _FAMILY.get(category, category)


def one_by_one(components: Any) -> list[tuple[int, Piece]] | None:
    """Every single piece in the app's order, with the place of its kind. None while a piece has no size."""
    out = []
    for n, (_, part) in enumerate(keyed(components)):
        size = size_cm(part)
        if size is None:
            return None
        piece = (str(part.get("category") or ""), str(part.get("name") or ""), float(size[0]) / 100, float(size[1]) / 100)
        out += [(n, piece)] * int(part.get("quantity") or 1)
    return out


def spots(pieces: list[Piece]) -> list[Spot]:
    order = range(len(pieces))
    if not pieces:
        return []
    anchor = max(order, key=lambda i: pieces[i][2] * pieces[i][3])
    rest = [i for i in order if i != anchor]
    kind = [family(category) for category, *_ in pieces]
    if kind[anchor] in _TABLES and rest and all(kind[i] in _SEATS for i in rest):
        return _around_a_table(pieces, anchor, rest)
    beds = [i for i in order if kind[i] == "bed"]
    if len(beds) == 1 and rest:
        return _around_a_bed(pieces, kind, beds[0])
    seats = [i for i in order if kind[i] in _SOFAS]
    if len(seats) >= 2 and all(kind[i] in _SOFAS | _BESIDE | {"coffee_table"} for i in order):
        return _a_u_of_sofas(pieces, kind, seats)
    return _in_a_row(pieces, list(order))


def _around_a_table(pieces: list[Piece], table: int, chairs: list[int]) -> list[Spot]:
    out: list[Spot] = [(0.0, 0.0, 0.0)] * len(pieces)
    span, deep = pieces[table][2], pieces[table][3]
    for side, members in ((-1.0, chairs[0::2]), (1.0, chairs[1::2])):  # front is -y
        for n, i in enumerate(members):
            out[i] = (-span / 2 + span / len(members) * (n + 0.5), side * (deep / 2 + GAP_M + pieces[i][3] / 2),
                      180.0 if side < 0 else 0.0)  # fmt: skip
    return out


def _in_a_row(pieces: list[Piece], row: list[int]) -> list[Spot]:
    out: list[Spot] = [(0.0, 0.0, 0.0)] * len(pieces)
    back = max(pieces[i][3] for i in row) / 2
    cursor = -(sum(pieces[i][2] for i in row) + GAP_M * (len(row) - 1)) / 2
    for i in row:
        out[i] = (cursor + pieces[i][2] / 2, back - pieces[i][3] / 2, 0.0)
        cursor += pieces[i][2] + GAP_M
    return out


def _around_a_bed(pieces: list[Piece], kind: list[str], bed: int) -> list[Spot]:
    order = range(len(pieces))
    foot = [i for i in order if i != bed and kind[i] not in _BESIDE and _FOOT.search(pieces[i][1])]
    beside = [i for i in order if kind[i] in _BESIDE]
    rest = [i for i in order if i != bed and i not in foot and i not in beside]
    out = _in_a_row(pieces, [*reversed(beside[0::2]), bed, *beside[1::2], *rest])
    bed_x, bed_y, _ = out[bed]
    cursor = bed_x - (sum(pieces[i][2] for i in foot) + GAP_M * (len(foot) - 1)) / 2
    for i in foot:
        out[i] = (cursor + pieces[i][2] / 2, bed_y - pieces[bed][3] / 2 - FOOT_ROOM_M - pieces[i][3] / 2, 0.0)
        cursor += pieces[i][2] + GAP_M
    return out


def _a_u_of_sofas(pieces: list[Piece], kind: list[str], seats: list[int]) -> list[Spot]:
    main = max(seats, key=lambda i: pieces[i][2] * pieces[i][3])
    sides = [i for i in seats if i != main]
    tables = [i for i in range(len(pieces)) if kind[i] == "coffee_table"]
    beside = [i for i in range(len(pieces)) if kind[i] in _BESIDE]
    out = _in_a_row(pieces, [*reversed(beside[0::2]), main, *beside[1::2]])
    main_x, main_y, _ = out[main]
    front = main_y - pieces[main][3] / 2
    table_width = max((pieces[i][2] for i in tables), default=0.0)
    left, right = sides[0::2], sides[1::2]
    way_in = WAY_IN_M if right else LEGROOM_M  # with seats on one side only, the other side is open
    legs = WAY_IN_M if len(left) > 1 else LEGROOM_M  # the first of two seats is reached past the second
    inner = max(pieces[main][2], table_width + legs + way_in if tables else 0.0) / 2
    table_x = main_x + min(0.0, inner - way_in - table_width / 2)
    for members, side in ((left, -1.0), (right, 1.0)):
        cursor = front - GAP_M
        for i in members:  # turned a quarter: its width runs along y, its front faces the middle
            out[i] = (main_x + side * (inner + pieces[i][3] / 2), cursor - pieces[i][2] / 2, 90.0 if side < 0 else 270.0)
            cursor -= pieces[i][2] + GAP_M
    cursor = front - LEGROOM_M
    for i in tables:
        out[i] = (table_x, cursor - pieces[i][3] / 2, 0.0)
        cursor -= pieces[i][3] + LEGROOM_M
    return out
