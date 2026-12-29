"""What people change about products.

A store's product: the change goes beside the store's data (studio.product_edits), field by field, each with who, when
and what the store said then. The store's row is never touched, "back to the store's value" is always possible, and a
later change by the store is shown next to the person's.

A product added by hand is a row of the extra store `own` (scraper.OWN_STORE): that row is ours, so it is changed itself.

Two people at once: every save names the version it was made from. An older one is refused, never written over.
"""

from __future__ import annotations

import secrets
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import RowMapping, insert, select, update
from sqlalchemy.orm import Session

from naqshkaar_dashboard import lengths, scraper
from naqshkaar_dashboard.models import ProductEdit
from naqshkaar_dashboard.services import history
from naqshkaar_dashboard.services.jobs import JobError, get_product, now_utc

SIZE = ("width_cm", "depth_cm", "height_cm")
# field -> the columns it stands for
FIELDS: dict[str, tuple[str, ...]] = {
    "title": ("title",), "description": ("description",), "price": ("price", "price_checked_at"),
    "in_stock": ("in_stock",), "category": ("category_id",), "size": SIZE, "color": ("color",),
    "material": ("material",), "product_url": ("product_url",), "components": ("components",),
}  # fmt: skip
MOST_PRICE = Decimal("99999999.99")


class Refused(JobError):
    """One field is not right. `field` says which, so the page can show it there."""

    def __init__(self, field: str, message: str):
        super().__init__(message, 422)
        self.field = field


# ------------------------------------------------------------------------------ reading one value


def _text(field: str, value: Any, most: int, *, needed: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise Refused(field, "This has to be text")
    value = "".join(c for c in value if c in "\n\t" or c.isprintable()).strip()
    if field != "description":
        value = " ".join(value.split())
    if needed and not value:
        raise Refused(field, "This cannot be empty")
    if len(value) > most:
        raise Refused(field, f"At most {most} characters")
    return value


def _price(value: Any) -> Decimal:
    if isinstance(value, float):
        raise Refused("price", "Send the price as text")
    try:
        price = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation as exc:
        raise Refused("price", "The price is not a number") from exc
    if not price.is_finite() or not 0 < price <= MOST_PRICE:
        raise Refused("price", "The price is more than 0")
    if price != price.quantize(Decimal("0.01")):
        raise Refused("price", "At most two decimals")
    return price.quantize(Decimal("0.01"))


def _day(value: Any) -> datetime:
    """The day the price was seen at the store. Today when nothing is said; never in the future."""
    if value in (None, ""):
        return now_utc()
    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise Refused("price", "The date of the price is not a date") from exc
    if day > now_utc().astimezone().date():
        raise Refused("price", "The price cannot be from a day that is still to come")
    if day < date(2020, 1, 1):
        raise Refused("price", "That date is too long ago")
    return min(datetime.combine(day, time(12), UTC), now_utc())


def link(value: Any, *, needed: bool = False) -> str:
    text = _text("product_url", value, 2048, needed=needed)
    if not text:
        return ""
    parts = urlsplit(text)
    try:
        port = parts.port
    except ValueError as exc:
        raise Refused("product_url", "The link is not right") from exc
    if parts.scheme != "https" or not parts.hostname or "." not in parts.hostname or parts.username or parts.password or port:
        raise Refused("product_url", "The link has to start with https:// and lead to a page of the store")
    if any(c.isspace() for c in text):
        raise Refused("product_url", "The link has a space in it")
    return text


def _size(value: Any) -> dict[str, Decimal]:
    if not isinstance(value, dict):
        raise Refused("size", "Give width, depth and height")
    out = {}
    for name, column in zip(("width", "depth", "height"), SIZE, strict=True):
        if value.get(name) in (None, ""):
            raise Refused("size", f"The {name} is missing: a size is all three")
        try:
            out[column] = lengths.to_cm(value[name])
        except ValueError as exc:
            raise Refused("size", f"{name.capitalize()}: {exc}") from exc
    return out


def category_id(db: Session, slug: Any) -> int:
    c = scraper.categories.c
    found = db.scalar(select(c.id).where(c.slug == str(slug)))
    if found is None:
        raise Refused("category", f"There is no category “{slug}”")
    return found


def pieces(db: Session, value: Any) -> list[dict[str, Any]]:
    """The pieces of a set, as the contract writes them. An empty list: it is one piece."""
    if not isinstance(value, list) or len(value) > 10:
        raise Refused("components", "At most 10 kinds of pieces")
    known = set(db.scalars(select(scraper.categories.c.slug)))
    out: list[dict[str, Any]] = []
    for n, raw in enumerate(value, 1):
        if not isinstance(raw, dict):
            raise Refused("components", f"Piece {n} is not right")
        name = _text("components", raw.get("name"), 80, needed=True)
        slug = str(raw.get("category") or "")
        if slug not in known:
            raise Refused("components", f"Piece {n} ({name}): choose its category")
        quantity = raw.get("quantity", 1)
        if not isinstance(quantity, int) or isinstance(quantity, bool) or not 1 <= quantity <= 20:
            raise Refused("components", f"Piece {n} ({name}): how many is a whole number from 1 to 20")
        piece: dict[str, Any] = {"name": name, "category": slug, "quantity": quantity}
        given = [raw.get(k) for k in ("width", "depth", "height")]
        if any(v not in (None, "") for v in given):  # a size is all three, or not known yet
            try:
                piece.update({k: format(lengths.to_cm(raw.get(k) or ""), "f") for k in ("width", "depth", "height")})
            except ValueError as exc:
                raise Refused("components", f"Piece {n} ({name}): {exc}") from exc
        source = raw.get("size_source")
        piece["size_source"] = source if source in ("store", "person") else "person"
        out.append(piece)
    if sum(p["quantity"] for p in out) == 1 and len(out) == 1:
        raise Refused("components", "One piece is no set: remove it, or add the others")
    return out


def _values(db: Session, field: str, value: Any, changes: dict[str, Any]) -> dict[str, Any]:
    if field == "title":
        return {"title": _text(field, value, 200, needed=True)}
    if field == "description":
        return {"description": _text(field, value, 5000)}
    if field in ("color", "material"):
        return {field: _text(field, value, 100)}
    if field == "price":
        return {"price": _price(value), "price_checked_at": _day(changes.get("price_date"))}
    if field == "in_stock":
        if not isinstance(value, bool):
            raise Refused(field, "In stock: yes or no")
        return {"in_stock": value}
    if field == "category":
        return {"category_id": category_id(db, value)}
    if field == "size":
        return dict(_size(value))
    if field == "product_url":
        return {"product_url": link(value, needed=True)}
    if field == "components":
        return {"components": pieces(db, value)}
    raise Refused(field, f"“{field}” cannot be changed here")


# ------------------------------------------------------------------------------ saving


def _edit_row(db: Session, product_id: int, version: int | None) -> ProductEdit:
    """The person's side of a product, locked. Refused when somebody saved since `version`."""
    edit = db.scalar(select(ProductEdit).where(ProductEdit.product_id == product_id).with_for_update())
    if edit is None:
        edit = ProductEdit(product_id=product_id, about={}, accepted_reasons=[], version=0)
        db.add(edit)
        db.flush()
    if version is not None and version != edit.version:
        raise JobError(f"Changed by {edit.updated_by or 'somebody'} {history.ago(edit.updated_at)}. Load it again, then change it.", 409)
    return edit


def _store_value(product: RowMapping, field: str) -> Any:
    return history.plain([product[c] for c in FIELDS[field]] if len(FIELDS[field]) > 1 and field != "price" else product[FIELDS[field][0]])


def raw_row(db: Session, product_id: int) -> RowMapping:
    """The store's own row, without anything a person changed."""
    row = db.execute(select(scraper.products).where(scraper.products.c.id == product_id)).mappings().first()
    if row is None:
        raise JobError(f"No product with id {product_id}", 404)
    return row


def is_own(product: RowMapping) -> bool:
    return product["store_slug"] == scraper.OWN_STORE


def _seen(db: Session, product_id: int) -> RowMapping:
    product = get_product(db, product_id)
    if product is None:
        raise JobError(f"No product with id {product_id}", 404)
    return product


def save(db: Session, product_id: int, changes: dict[str, Any], by: str, *, version: int | None, reset: list[str] | None = None) -> None:
    """Change fields, and put others back to the store's value. All of it or nothing."""
    product = _seen(db, product_id)
    own = is_own(product)
    edit = _edit_row(db, product_id, version)
    store = raw_row(db, product_id)
    about, before, after = dict(edit.about or {}), {}, {}
    for field in reset or []:
        if field not in FIELDS:
            raise Refused(field, f"“{field}” cannot be changed here")
        if own:
            raise Refused(field, "This product was added here: there is no value of a store to go back to")
        if field in about:
            before[field], after[field] = _store_value(product, field), _store_value(store, field)
            for column in FIELDS[field]:
                setattr(edit, column, None)
            about.pop(field)
            if field == "components":
                _pieces_as_the_store_says(db, product, store, edit, about, before, after)
    direct: dict[str, Any] = {}
    for field, value in changes.items():
        if field in ("price_date", "retailer"):
            continue
        values = _values(db, field, value, changes)
        before[field] = _store_value(product, field)
        if own:
            direct.update(_own_columns(db, field, values))
        else:
            for column, v in values.items():
                setattr(edit, column, v)
            about[field] = {"by": by, "at": now_utc().isoformat(), "was": _store_value(store, field)}
        new = [values[c] for c in FIELDS[field]] if len(values) > 1 and field != "price" else values[FIELDS[field][0]]
        after[field] = history.plain(new)
        if field == "components":
            _follow_the_pieces(db, product, value, values["components"])
            values = _size_of_the_main_piece(values["components"], product) if "size" not in changes else {}
            if values and own:
                direct.update(_own_columns(db, "size", values))
            elif values:
                for column, v in values.items():
                    setattr(edit, column, v)
                about["size"] = {"by": by, "at": now_utc().isoformat(), "was": _store_value(store, "size")}
            if values:
                before["size"], after["size"] = _store_value(product, "size"), history.plain(list(values.values()))
    if own and "retailer" in changes:
        name = _text("retailer", changes["retailer"], 40, needed=True)
        before["retailer"], after["retailer"] = product["retailer"], name
        direct["attributes"] = {**(store["attributes"] or {}), "own": {**((store["attributes"] or {}).get("own") or {}), "retailer": name}}
    elif "retailer" in changes:
        raise Refused("retailer", "The store of this product is known")
    if not before and not after:
        return
    if direct:
        db.execute(update(scraper.products).where(scraper.products.c.id == product_id).values(**direct, updated_at=now_utc()))
    edit.about = about
    _touched(edit, by)
    db.flush()
    history.note(db, by, "pieces_changed" if "components" in after and set(after) <= {"components", "size"} else "product_changed", product_id=product_id,
                 title=product["title"], before=before, after=after)  # fmt: skip


def _follow_the_pieces(db: Session, product: RowMapping, sent: list[dict[str, Any]], written: list[dict[str, Any]]) -> None:
    """Pictures and models of a piece stay with it when it gets another name: the page sends the old key as `was`."""
    from naqshkaar_dashboard import parts
    from naqshkaar_dashboard.services import pieces as models

    keys = [k for k, _ in parts.keyed(written)]
    moves = {str(raw["was"]): keys[n] for n, raw in enumerate(sent) if raw.get("was")}
    models.renamed(db, product["id"], product["components"], written, moves)


def _pieces_as_the_store_says(db: Session, product: RowMapping, store: RowMapping, edit: ProductEdit, about: dict[str, Any],
                              before: dict[str, Any], after: dict[str, Any]) -> None:  # fmt: skip
    """Back to the store's list: pictures and models go back to the store's names, and the product's size is that of the
    store's main piece again."""
    from naqshkaar_dashboard.services import pieces as models

    models.renamed(db, product["id"], product["components"], store["components"], models.back_to(product["components"], store["components"]))
    values = _size_of_the_main_piece(store["components"] or [], product)
    if not values or "size" not in about:
        return
    before["size"], after["size"] = _store_value(product, "size"), history.plain(list(values.values()))
    if all(values[k] == store[k] for k in SIZE):  # it was only the pieces that gave it another size
        values = dict.fromkeys(SIZE)
        about.pop("size")
    for column, v in values.items():
        setattr(edit, column, v)


def _size_of_the_main_piece(components: list[dict[str, Any]], product: RowMapping) -> dict[str, Decimal]:
    """The product's own size is that of its largest piece (contract/catalogue-product/v1). Empty: it is that already, or
    no piece has a size."""
    from naqshkaar_dashboard import parts

    place = parts.main_place(components)
    size = parts.size_cm(parts.keyed(components)[place][1]) if place is not None else None
    if size is None or size == tuple(product[k] for k in SIZE):
        return {}
    return dict(zip(SIZE, size, strict=True))


def _own_columns(db: Session, field: str, values: dict[str, Any]) -> dict[str, Any]:
    out = {k: (v if v != "" else None) for k, v in values.items()}
    if field == "price":
        return {"price": values["price"], "last_scraped_at": values["price_checked_at"]}
    if field == "size":
        out.update(dimension_source="manual", dimension_confidence="high", review_reasons=[], needs_review=False)
    if field == "category":
        out.update(category_source="manual", placement_type=_placement(db, values["category_id"]))
    if field == "components":
        out["components"] = values["components"] or None
    if field == "product_url":
        out["product_url"] = out["source_url"] = values["product_url"]
    return out


def _placement(db: Session, category: int) -> str | None:
    return db.scalar(select(scraper.categories.c.placement_type).where(scraper.categories.c.id == category))


def _touched(edit: ProductEdit, by: str) -> None:
    edit.version = (edit.version or 0) + 1
    edit.updated_by, edit.updated_at = by, now_utc()


def accept_reason(db: Session, product_id: int, reason: str, by: str, *, version: int | None) -> None:
    """A person looked at what the scraper asks about: it is right as it is."""
    product = _seen(db, product_id)
    if reason not in (product["review_reasons"] or []):
        raise JobError("This question is settled already", 409)
    if reason.startswith("change_held"):
        raise JobError("Decide on the Stores page whether the store is right: the scraper must know it too", 409)
    if reason.startswith(("dimension", "multiple_dimension", "set_parts_missing", "dimensions_missing")):
        raise JobError("Set the size itself: then it is known who says so", 409)
    edit = _edit_row(db, product_id, version)
    edit.accepted_reasons = [*(edit.accepted_reasons or []), reason]
    _touched(edit, by)
    history.note(db, by, "reason_accepted", product_id=product_id, title=product["title"], before=reason)


def shown(db: Session, product_id: int) -> dict[str, Any]:
    """The person's side of a product, for its page: every changed field with the store's value then and now."""
    product, store = _seen(db, product_id), raw_row(db, product_id)
    edit = db.get(ProductEdit, product_id)
    fields = {}
    for field, about in ((edit.about if edit else None) or {}).items():
        if field not in FIELDS:
            continue
        now, then = _store_value(store, field), about.get("was")
        changed = now != then
        if field == "category":  # people read names, not numbers
            c = scraper.categories.c
            names = dict(db.execute(select(c.id, c.name).where(c.id.in_([i for i in (now, then) if i is not None]))).tuples().all())
            now, then = names.get(now), names.get(then)
        fields[field] = {"by": about["by"], "at": about["at"], "store": now, "store_then": then, "store_changed": changed}
    return {
        "version": edit.version if edit else 0, "own": is_own(product), "changed": fields,
        "updated_by": edit.updated_by if edit else None, "updated_at": history.plain(edit.updated_at) if edit else None,
        "accepted_reasons": list(edit.accepted_reasons or []) if edit else [],
        "buy_link": buy_link(db, product),
    }  # fmt: skip


def buy_link(db: Session, product: RowMapping) -> dict[str, Any]:
    """Will the app show a Buy link? Only for a store it knows, with a link on that store's own domain
    (`backend/app/ingestion/supabase/writer.py` in the app). Everything else says "Buy link coming soon"."""
    url = product["product_url"] or ""
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    s = scraper.stores.c
    for name, base in db.execute(select(s.name, s.base_url).where(s.slug != scraper.OWN_STORE)):
        domain = (urlsplit(base or "").hostname or "").removeprefix("www.")
        if (product["retailer"] or "").casefold() == (name or "").casefold():
            if domain and (host == domain or host.endswith("." + domain)):
                return {"shown": True, "why": f"The app shows a Buy link to {host}."}
            return {"shown": False, "why": f"The link is not on {name}'s own site"
                                           f"{f' ({domain})' if domain else ''}: the app says “Buy link coming soon”."}  # fmt: skip
    return {"shown": False, "why": f"The app does not know the store “{product['retailer']}”: it says “Buy link coming soon”."}


# ------------------------------------------------------------------------------ products added by hand


def own_store(db: Session) -> int:
    s = scraper.stores
    found = db.scalar(select(s.c.id).where(s.c.slug == scraper.OWN_STORE))
    if found is None:
        found = db.execute(insert(s).values(slug=scraper.OWN_STORE, name="Added by us", base_url="").returning(s.c.id)).scalar_one()
    return found


def add(db: Session, data: dict[str, Any], by: str) -> int:
    """A product a person types in. Returns its number."""
    title = _text("title", data.get("title"), 200, needed=True)
    retailer = _text("retailer", data.get("retailer"), 40, needed=True)
    category = category_id(db, data.get("category"))
    size = _size(data.get("size"))
    price, seen = _price(data.get("price")), _day(data.get("price_date"))
    url = link(data.get("product_url"))
    parts = pieces(db, data["components"]) if data.get("components") else None
    if parts:
        size.update(_size_of_the_main_piece(parts, {**dict.fromkeys(SIZE), **size}))
    label = _text("variant_label", data.get("variant_label"), 120)
    name = f"own-{secrets.token_hex(6)}"
    values = dict(
        store_id=own_store(db), source_product_id=name, source_url=url, title=title,
        description=_text("description", data.get("description"), 5000) or None, category_id=category,
        category_source="manual", placement_type=_placement(db, category), color=_text("color", data.get("color"), 100) or None,
        material=_text("material", data.get("material"), 100) or None, price=price, currency="PKR",
        in_stock=data.get("in_stock") is not False, **size, dimension_source="manual", dimension_confidence="high",
        needs_review=False, review_reasons=[], product_url=url, attributes={"own": {"retailer": retailer, "by": by}},
        is_active=True, model_status="needs_model", needs_model_refresh=False, first_seen_at=now_utc(),
        last_scraped_at=seen, updated_at=now_utc(), line_id=data.get("line_id") or f"own:{name}",
        variant_label=label or None, components=parts,
    )  # fmt: skip
    product_id = db.execute(insert(scraper.products).values(**values).returning(scraper.products.c.id)).scalar_one()
    db.add(ProductEdit(product_id=product_id, about={}, accepted_reasons=[], version=1, updated_by=by, updated_at=now_utc()))
    db.flush()
    history.note(db, by, "product_added", product_id=product_id, title=title,
                 after={"title": title, "store": retailer, "price": price, "size": list(size.values())})  # fmt: skip
    return product_id


def copy(db: Session, product_id: int, data: dict[str, Any], by: str) -> int:
    """Another colour or size of a product, as a product added by hand in the same line. What is not given is taken over;
    pictures and models are not: they show the other colour."""
    source = _seen(db, product_id)
    label = _text("variant_label", data.get("variant_label"), 120, needed=True)
    slug = db.scalar(select(scraper.categories.c.slug).where(scraper.categories.c.id == source["category_id"]))
    size = data.get("size") or {n: source[c] for n, c in zip(("width", "depth", "height"), SIZE, strict=True)}
    line = source["line_id"]
    if not line:  # the first of its line: both get the same one
        line = f"own:line-{secrets.token_hex(6)}"
        if is_own(source):
            db.execute(update(scraper.products).where(scraper.products.c.id == product_id).values(line_id=line))
    components = _main_piece_with_size(source["components"], size) if data.get("size") else source["components"]
    new = add(db, {
        "title": data.get("title") or source["title"], "retailer": source["retailer"], "category": data.get("category") or slug,
        "size": size, "price": data.get("price") or source["price"],
        "price_date": data.get("price_date") or (source["price_checked_at"].date().isoformat() if source["price_checked_at"] else None),
        "color": data.get("color") or (label if data.get("color") is None else ""), "material": data.get("material") or source["material"] or "",
        "description": source["description"] or "", "product_url": data.get("product_url") or source["product_url"] or "",
        "in_stock": data.get("in_stock", source["in_stock"] is not False), "components": components,
        "variant_label": label, "line_id": line,
    }, by)  # fmt: skip
    history.note(db, by, "product_copied", product_id=product_id, title=source["title"], after={"product_id": new, "label": label})
    return new


def _main_piece_with_size(components: Any, size: dict[str, Any]) -> Any:
    """The same set in another size: its main piece has the size that was typed."""
    from naqshkaar_dashboard import parts

    place = parts.main_place(components)
    if place is None:
        return components
    typed = _size(size)
    own = {name: str(typed[column]) for name, column in zip(("width", "depth", "height"), SIZE, strict=True)}
    return [{**part, **own} if n == place else part for n, part in enumerate(components)]


def working_list(db: Session, product_ids: list[int], on: bool, by: str) -> int:
    """Put products on the working list, or take them off. Returns how many that changed."""
    from sqlalchemy import delete, func

    from naqshkaar_dashboard.models import SelectedProduct

    have = set(db.scalars(select(SelectedProduct.product_id)))
    wanted = [i for i in dict.fromkeys(product_ids) if (i in have) != on]
    if on:
        last = db.scalar(select(func.max(SelectedProduct.position)))
        for n, i in enumerate(wanted, 1 + (last if last is not None else -1)):
            db.add(SelectedProduct(product_id=i, position=n))
    elif wanted:
        db.execute(delete(SelectedProduct).where(SelectedProduct.product_id.in_(wanted)))
    if wanted:
        db.flush()
        history.note(db, by, "selected", after={"on" if on else "off": wanted[:200], "count": len(wanted)})
    return len(wanted)


