"""The rows entered into Supabase by hand, next to what would replace each of them. Reads only; writes nothing.

The owner reads the list and says which rows to replace. Replacing one is then
`naqshkaar-dashboard publish <product id> --replaces <row id>`: the same row, so designs that use it keep working.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import scraper
from naqshkaar_dashboard.models import Publication
from naqshkaar_dashboard.services import publish
from naqshkaar_dashboard.storage import Storage
from naqshkaar_dashboard.supabase import Supabase


@dataclass
class Change:
    supabase_id: str
    name: str
    product_url: str | None
    product_id: int | None = None  # the scraped product that would take this row's place
    matched_by: str = "nothing"  # link | page | name | nothing
    others: list[int] = field(default_factory=list)  # more colours or sizes on the same page
    ready: bool = False
    why_not: list[str] = field(default_factory=list)
    old: dict[str, Any] = field(default_factory=dict)
    new: dict[str, Any] = field(default_factory=dict)


COMPARED = ("name", "category", "price", "width", "depth", "height", "color", "material", "in_stock", "model_path")
_STOP = {"the", "and", "with", "seater", "size", "cm", "in", "of", "for", "set"}


def _page(url: str | None) -> tuple[str, str | None]:
    """(the page without its query, the variant it names)."""
    parts = urlsplit(url or "")
    variant = parse_qs(parts.query).get("variant", [None])[0]
    return f"{parts.netloc.removeprefix('www.')}{parts.path.rstrip('/')}".lower(), variant


def _words(text: str | None) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP}


def _match(row: dict[str, Any], products: list[Any]) -> tuple[str, list[Any]]:
    page, variant = _page(row.get("product_url"))
    if page:
        same = [p for p in products if _page(p["product_url"])[0] == page]
        exact = [p for p in same if variant and _page(p["product_url"])[1] == variant]
        if exact:
            return "link", exact + [p for p in same if p not in exact]
        if same:
            # no variant in the old link: the colour it was entered with decides
            colour = _words(row.get("color")) | _words(row.get("name"))
            return "page", sorted(same, key=lambda p: -len(colour & (_words(p["variant_label"]) | _words(p["color"]))))
    name = _words(row.get("name"))
    close = [(len(name & _words(p["title"])) / len(name | _words(p["title"])), p) for p in products if name]
    close = sorted((c for c in close if c[0] >= 0.6), key=lambda c: -c[0])
    return ("name", [p for _, p in close]) if close else ("nothing", [])


def plan(db: Session, storage: Storage, supabase: Supabase) -> list[Change]:
    rows = supabase.all_rows()
    ours = set(db.scalars(select(Publication.supabase_id).where(Publication.status == "published")))
    products = list(db.execute(select(scraper.catalogue)).mappings())
    columns = set(rows[0]) if rows else set()
    out = []
    for row in rows:
        if str(row["id"]) in ours:
            continue
        change = Change(str(row["id"]), row.get("name") or "", row.get("product_url"))
        change.old = {k: row.get(k) for k in COMPARED}
        how, found = _match(row, products)
        change.matched_by = how
        if not found:
            change.why_not = ["This product has not been scraped."]
            out.append(change)
            continue
        product = found[0]
        change.product_id, change.others = product["id"], [p["id"] for p in found[1:]]
        reasons, asset, _ = publish.blockers(db, storage, product["id"])
        change.ready, change.why_not = not reasons, reasons
        store, category, _ = publish.context(db, product)
        if product["price"] is not None and None not in (product["width_cm"], product["depth_cm"], product["height_cm"]):
            path = f"models/{category}/{publish.handle(product['source_product_id'])}-{asset.id.hex[:8] if asset else '(no model yet)'}.glb"
            new = publish.build_row(product, store, category, publish.load_config(), path, "")
            new = {**new, **publish.for_table(new, columns)}
            change.new = {k: new.get(k) for k in COMPARED}
        out.append(change)
    return out


def render(changes: list[Change]) -> str:
    ready = sum(c.ready for c in changes)
    lines = [
        "# Rows entered by hand, and what would replace them",
        "",
        f"{len(changes)} rows; {ready} can be replaced now. Nothing has been changed.",
        "To replace one, run the command given under it.",
    ]
    for c in changes:
        lines += ["", f"## {c.name or c.supabase_id}", "", f"Supabase row `{c.supabase_id}`, {c.product_url or 'no link'}"]
        if c.product_id is None:
            lines.append("No scraped product matches it.")
            continue
        lines.append(f"Product {c.product_id}, matched by {c.matched_by}."
                     + (f" Other variants: {', '.join(map(str, c.others))}." if c.others else ""))  # fmt: skip
        command = f"`naqshkaar-dashboard publish {c.product_id} --replaces {c.supabase_id}`"
        lines.append(f"Ready: {command}" if c.ready else "Not ready: " + " ".join(c.why_not))
        if c.new:
            lines += ["", "| | now | new |", "|---|---|---|"]
            for key in COMPARED:
                old, new = c.old.get(key), c.new.get(key)
                mark = "" if str(old) == str(new) else " *"
                lines.append(f"| {key}{mark} | {_cell(old)} | {_cell(new)} |")
    return "\n".join(lines) + "\n"


def _cell(value: Any) -> str:
    return "" if value is None else str(value).replace("|", "/").replace("\n", " ")[:90]
