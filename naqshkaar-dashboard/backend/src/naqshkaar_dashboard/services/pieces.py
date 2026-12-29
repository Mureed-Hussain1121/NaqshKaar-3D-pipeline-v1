"""One model per piece of a set. The main piece is the product itself; every other kind of piece gets its model in one of
these ways, whichever a person takes:

    own photo    the store shows it alone: that picture belongs to the piece from then on
    cut out      out of the photo of the whole set, with "Click the object" or a box
    sold alone   the same piece is a product of its own, with a model
    split        the model of the whole set is cut (split.py)
    none         the app draws a labelled box

A model of a piece is checked, fitted to the piece's own size and reviewed like any other.
"""

from __future__ import annotations

import base64
import hashlib
import io
import math
import re
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from naqshkaar_dashboard import mesh, parts, quality, scraper, split
from naqshkaar_dashboard.models import (
    ACTIVE_JOB_STATUSES,
    Asset,
    GenerationJob,
    ProductPicture,
    candidate_order,
)
from naqshkaar_dashboard.services import assets, history, publish
from naqshkaar_dashboard.services.jobs import JobError, get_product, now_utc, product_of
from naqshkaar_dashboard.storage import Storage

OF_A_PIECE = (GenerationJob, ProductPicture, Asset)
_SAME_KIND = (frozenset({"nightstand", "side_table"}), frozenset({"chair", "study_chair"}), frozenset({"stool", "ottoman"}))
_NO_NAME = frozenset({"the", "a", "set", "bed", "king", "queen", "single", "double", "kids", "wooden", "modern", "new", "sofa", "l", "shape"})


def set_of(db: Session, product_id: int) -> Any:
    product = get_product(db, product_id)
    if product is None:
        raise JobError(f"No product with id {product_id}", 404)
    if not parts.is_set(product):
        raise JobError("This product is one piece. Write down its pieces first, on its page", 409)
    return product


def _piece(db: Session, product_id: int, key: str | None) -> str | None:
    """The key, once it is sure that the set has this piece. The main piece is the product itself: None."""
    product = set_of(db, product_id)
    keys = [k for k, _ in parts.keyed(product["components"])]
    if key is None or (key in keys and keys.index(key) == parts.main_place(product["components"])):
        return None
    if key not in keys:
        raise JobError(f"This set has no piece “{key}”", 404)
    return key


# ------------------------------------------------------------------------------ what there is


def shown(db: Session, storage: Storage, product_id: int) -> dict[str, Any]:
    """The pieces with their models, and where the app will put them. An empty list: it is no set."""
    from naqshkaar_dashboard import serializers

    product = get_product(db, product_id)
    if product is None:
        raise JobError(f"No product with id {product_id}", 404)
    listed = parts.keyed(product["components"]) if parts.is_set(product) else []
    main = parts.main_place(product["components"]) if listed else None
    made: dict[str | None, list[Asset]] = {}
    for asset in db.scalars(select(Asset).where(Asset.product_id == product_id)):
        made.setdefault(asset.piece, []).append(asset)
    jobs_: dict[str | None, list[GenerationJob]] = {}
    for job in db.scalars(select(GenerationJob).where(GenerationJob.product_id == product_id).order_by(GenerationJob.created_at)):
        jobs_.setdefault(job.piece, []).append(job)
    photos: dict[str | None, list[int]] = {}
    for picture_id, piece in db.execute(select(ProductPicture.id, ProductPicture.piece).where(ProductPicture.product_id == product_id)):
        photos.setdefault(piece, []).append(picture_id)

    items, files = [], {}
    for n, (key, part) in enumerate(listed):
        piece = None if n == main else key
        found = sorted(made.get(piece, []), key=candidate_order)
        best = next((a for a in found if a.status not in ("rejected", "needs_correction")), None)
        active = [j for j in jobs_.get(piece, []) if j.status in ACTIVE_JOB_STATUSES]
        last = (jobs_.get(piece) or [None])[-1]
        size = parts.size_cm(part)
        approved = next((a for a in found if a.status == "approved"), None)
        files[n] = best
        items.append({
            "key": key, "name": part.get("name"), "category": part.get("category"), "quantity": int(part.get("quantity") or 1),
            "size_cm": [float(v) for v in size] if size else None, "size_source": part.get("size_source") or "store", "main": n == main,
            "picture_ids": sorted(photos.get(piece, [])), "models": [serializers.asset(a) for a in found],
            "state": ("no_size" if size is None else "approved" if approved else "making" if active or any(
                a.status in ("received", "checking") for a in found) else "to_review" if best else
                "failed" if last is not None and last.status == "failed" else "none"),
            "sold_alone": sold_alone(db, product, part) if n != main else [],
        })  # fmt: skip
    return {"product_id": product_id, "title": product["title"], "count": parts.how_many(product), "pieces": items,
            "placed": _placed(storage, listed, files)}  # fmt: skip


def _placed(storage: Storage, listed: list[tuple[str, dict]], files: dict[int, Asset | None]) -> list[dict[str, Any]] | None:
    """Every single piece where the app will put it, with its model as the app gets it (or none: a box)."""
    singles = parts.one_by_one([part for _, part in listed])
    if singles is None:
        return None
    out = []
    for (n, _), (x, y, turn) in zip(singles, parts.spots([p for _, p in singles]), strict=True):
        key, part = listed[n]
        asset = files.get(n)
        size = parts.size_cm(part)
        light = (asset.metrics or {}).get("web_sha256") if asset is not None else None
        ready = asset is not None and asset.web_path and light and not publish.shown_as_a_box(asset) and storage.exists(asset.web_path)
        out.append({"key": key, "name": part.get("name"), "x": round(x, 4), "y": round(y, 4), "turn": turn,
                    "size_m": [float(v) / 100 for v in size],
                    "file_url": f"/api/assets/{asset.id}/web-file?v={light[:12]}" if ready else None,
                    "approved": bool(ready and asset.status == "approved")})  # fmt: skip
    return out


def _line_word(title: str) -> str | None:
    """"Harold King Bed With 2 Side Tables" is of the line "harold"."""
    word = (re.findall(r"[a-z0-9]+", title.casefold()) or [""])[0]
    return word if len(word) > 2 and word not in _NO_NAME else None


def _same_kind(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return False
    return parts.family(a) == parts.family(b) or any({a, b} <= group for group in _SAME_KIND)


def sold_alone(db: Session, product: Any, part: dict[str, Any]) -> list[dict[str, Any]]:
    """The same piece as a product of its own, or as a piece of another set, in the same line of the same store. With its
    model when there is one; without, the page links to it."""
    line = _line_word(product["title"])
    size = parts.size_cm(part)
    if line is None:
        return []
    c = scraper.catalogue.c
    rows = db.execute(
        select(c.id, c.title, c.category_id, c.width_cm, c.depth_cm, c.height_cm, c.components, scraper.categories.c.slug)
        .join(scraper.categories, scraper.categories.c.id == c.category_id)
        .where(c.store_id == product["store_id"], c.id != product["id"], c.deleted_at.is_(None), c.title.ilike(f"{line}%"))
        .order_by(c.id)
    ).mappings().all()  # fmt: skip
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    models: dict[tuple[int, str | None], Asset] = {}
    for asset in db.scalars(select(Asset).where(Asset.product_id.in_(ids), Asset.status == "approved").order_by(Asset.reviewed_at)):
        models[asset.product_id, asset.piece] = asset
    out = []
    for row in rows:
        if parts.is_set(row):
            for key, other in parts.others(row["components"]).items():
                if (row["id"], key) in models and _same_kind(other.get("category"), part.get("category")):
                    out.append(_offer(row, f"{row['title']}: {other['name']}", parts.size_cm(other), models[row["id"], key], size))
        elif _same_kind(row["slug"], part.get("category")):
            theirs = tuple(row[k] for k in ("width_cm", "depth_cm", "height_cm"))
            out.append(_offer(row, row["title"], theirs if all(theirs) else None, models.get((row["id"], None)), size))
    return sorted(out, key=lambda o: (o["asset_id"] is None, o["difference"] is None, o["difference"] or 0))[:6]


def _offer(row: Any, title: str, theirs: Any, asset: Asset | None, size: Any) -> dict[str, Any]:
    far = max(abs(float(a) - float(b)) / float(b) for a, b in zip(theirs, size, strict=True)) if theirs and size else None
    return {"product_id": row["id"], "title": title, "asset_id": str(asset.id) if asset else None,
            "size_cm": [float(v) for v in theirs] if theirs else None, "difference": round(far, 3) if far is not None else None}  # fmt: skip


# ------------------------------------------------------------------------------ the ways to a model


def give_picture(db: Session, picture: ProductPicture, key: str | None, by: str) -> None:
    """This picture shows this piece alone (None: the main piece, or the whole set)."""
    piece = _piece(db, picture.product_id, key)
    if picture.origin == "set" and piece is None:
        raise JobError("This cut-out was made for a piece: put it in the bin instead", 409)
    if picture.piece == piece:
        return
    before, was_chosen = picture.piece, picture.chosen
    picture.chosen, picture.chosen_by = False, None
    db.flush()
    picture.piece, picture.mark = piece, None
    if piece is not None and picture.cutout_path:
        picture.accepted_by = None  # it was accepted as another thing
    db.flush()
    from naqshkaar_dashboard.services import pictures

    if was_chosen and before is None:
        pictures.preselect(db, picture.product_id)
    if piece is not None and pictures.chosen(db, picture.product_id, piece) is None and picture.stored_path and not picture.error:
        pictures.set_chosen(db, picture, by)
    history.note(db, by, "picture_piece", product_id=picture.product_id, ref=picture.id, before=before, after=piece)


def from_the_sets_photo(db: Session, storage: Storage, picture: ProductPicture, key: str, by: str) -> ProductPicture:
    """The same photo once more, for one piece: its outline starts empty and a person points at the piece."""
    piece = _piece(db, picture.product_id, key)
    if piece is None:
        raise JobError("The main piece is cut out on the product's own picture", 409)
    if not picture.stored_path or not storage.exists(picture.stored_path):
        raise JobError("Fetch the picture first", 409)
    address = f"set:{picture.id}:{piece}"
    known = db.scalar(select(ProductPicture).where(ProductPicture.product_id == picture.product_id, ProductPicture.source_url == address)
                      .execution_options(include_deleted=True))  # fmt: skip
    if known is not None:
        known.deleted_at = known.deleted_by = None
        return known
    copy = ProductPicture(
        product_id=picture.product_id, piece=piece, source_url=address, position=picture.position, listed=True, origin="set",
        stored_path=picture.stored_path, sha256=picture.sha256, width_px=picture.width_px, height_px=picture.height_px,
        scores=dict(picture.scores or {}), score=picture.score, cutout_meta={}, chosen=False, confirmed={}, ai_mark=picture.ai_mark,
        added_by=by, file_name=picture.file_name,
    )  # fmt: skip
    db.add(copy)
    db.flush()
    from naqshkaar_dashboard.services import pictures

    if pictures.chosen(db, picture.product_id, piece) is None:
        pictures.set_chosen(db, copy, by)
    history.note(db, by, "picture_piece", product_id=picture.product_id, ref=copy.id, after=piece)
    return copy


def use_model(db: Session, storage: Storage, product_id: int, key: str, asset_id: uuid.UUID, by: str) -> Asset:
    """The model of the same piece sold alone, for this piece: a copy, fitted to this piece's own size."""
    piece = _piece(db, product_id, key)
    source = db.get(Asset, asset_id)
    if source is None:
        raise JobError("There is no such model", 404)
    if piece is None:
        raise JobError("The main piece has the product's own model", 409)
    if source.status != "approved":
        raise JobError("Approve that model first, on its own product", 409)
    theirs, mine = product_of(db, source), get_product(db, product_id)
    if theirs is None or theirs["store_id"] != mine["store_id"]:
        raise JobError("Only a model of the same store's piece can be used", 409)
    if not storage.exists(source.glb_path):
        raise JobError("The file of that model is gone", 409)
    asset = _new(db, storage, product_id, piece, storage.path(source.glb_path).read_bytes(), engine_code=source.engine_code,
                 yaw_deg=source.yaw_deg, picture_id=source.picture_id,
                 meta={"same_piece_as": {"asset": str(source.id), "product": source.product_id, "title": theirs["title"]}})  # fmt: skip
    history.note(db, by, "piece_model", product_id=product_id, ref=asset.id, title=mine["title"],
                 after={"piece": piece, "from": theirs["title"]})  # fmt: skip
    return asset


def _new(db: Session, storage: Storage, product_id: int, piece: str | None, data: bytes, *, engine_code: str | None, yaw_deg: int,
         picture_id: int | None, meta: dict[str, Any], uploaded_by: str | None = None) -> Asset:  # fmt: skip
    product = get_product(db, product_id, piece)
    asset_id = uuid.uuid4()
    asset = Asset(
        id=asset_id, product_id=product_id, piece=piece, engine_code=engine_code, status="received", glb_path=f"assets/{asset_id}.glb",
        size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), candidate=0, yaw_deg=yaw_deg, picture_id=picture_id,
        target_width_cm=product["width_cm"], target_depth_cm=product["depth_cm"], target_height_cm=product["height_cm"],
        runtime_meta=meta, worker_scores={}, metrics={}, uploaded_by=uploaded_by,
    )  # fmt: skip
    storage.write(asset.glb_path, data)
    db.add(asset)
    db.flush()
    return asset


# ------------------------------------------------------------------------------ splitting


def _whole(db: Session, storage: Storage, asset: Asset, turn: int | None) -> tuple[Any, dict, bytes, int]:
    """The model of the whole set with its own proportions, standing with its front to +Z, and how far it was turned for
    that. The check turns a model until it fits the size of the main piece, which says nothing about a whole set: without
    `turn` it stands the way the set is wide and deep."""
    product = set_of(db, asset.product_id)
    if asset.piece is not None:
        raise JobError("This is the model of one piece already", 409)
    if asset.status in ("received", "checking") or not asset.fit_path or not storage.exists(asset.fit_path):
        raise JobError("This model has not been checked yet", 409)
    gltf, binary = mesh.read_glb(storage.path(asset.fit_path).read_bytes())
    back = assets.own_proportions(asset)
    if turn is None:
        turn, wanted, size = 0, split.layout(product["components"]), asset.fitted_extents_m
        if wanted is not None and asset.auto_yaw_deg % 180 and size:
            now = size["width"] * back[0, 0] / (size["depth"] * back[2, 2])
            wish = wanted[0] / wanted[1]
            if abs(math.log(1 / now / wish)) < abs(math.log(now / wish)):
                turn = -asset.auto_yaw_deg % 360
    return product, mesh.wrap_scene(gltf, mesh.yaw_matrix(turn) @ back, "own_shape"), binary or b"", turn


def split_view(db: Session, storage: Storage, asset: Asset, turn: int | None = None) -> dict[str, Any]:
    """The model from the front and from above, with cuts that make sense."""
    product, gltf, binary, turn = _whole(db, storage, asset, turn)
    surface = quality.sample(assets._load_scene(mesh.write_glb(gltf, binary))[0], 450_000)
    lo, hi = surface.points.min(axis=0), surface.points.max(axis=0)
    found = split.suggest(surface.points, product["components"])

    def address(from_above: bool) -> str:
        buffer = io.BytesIO()
        split.picture(surface.points, surface.normals, surface.colour, from_above=from_above).save(buffer, "WEBP", quality=88)
        return "data:image/webp;base64," + base64.b64encode(buffer.getvalue()).decode()

    return {
        "asset_id": str(asset.id), "turn": turn, "front": address(False), "above": address(True), "size_m": [round(float(v), 3) for v in hi - lo],
        "x": found.x, "z": found.z, "names": found.names, "how": found.how,
        "pieces": [{"key": k, "name": p.get("name"), "quantity": p.get("quantity") or 1} for k, p in parts.keyed(product["components"])],
    }  # fmt: skip


def cut(db: Session, storage: Storage, asset: Asset, x: list[float], z: list[float], names: list[list[str | None]], by: str,
        *, turn: int = 0) -> list[Asset]:  # fmt: skip
    """One model per named part. The main piece's becomes a model of the product itself. The whole model is sent back when it
    still waited for a look: it stands for no piece."""
    product, gltf, binary, _ = _whole(db, storage, asset, turn)
    keys = {k: _piece(db, asset.product_id, k) for row in names for k in row if k}
    if len(keys) == 0:
        raise JobError("Name at least one part")
    try:
        files = split.cut(gltf, binary, x, z, names)
    except ValueError as exc:
        raise JobError(str(exc)) from exc
    made = [
        _new(db, storage, asset.product_id, keys[key], data, engine_code=asset.engine_code, yaw_deg=0, picture_id=asset.picture_id,
             meta={"split_from": {"asset": str(asset.id), "x": x, "z": z, "turn": turn}, "part": key}, uploaded_by=asset.uploaded_by)
        for key, data in files.items()
    ]  # fmt: skip
    if asset.status == "in_review":
        asset.status, asset.reject_reason, asset.review_note = "rejected", "other", "It was split into its pieces."
        asset.reviewed_by, asset.reviewed_at = by, now_utc()
    history.note(db, by, "model_split", product_id=asset.product_id, ref=asset.id, title=product["title"], after=sorted(files))
    return made


# ------------------------------------------------------------------------------ keeping the pieces and their models together


def renamed(db: Session, product_id: int, before: Any, after: Any, moves: dict[str, str]) -> None:
    """The list of pieces was changed. What belonged to a piece that got another name goes along (`moves`: old key -> new
    key). A piece that is now the main one hands its things to the product, and the other way round."""

    def places(components: Any) -> dict[str, str | None]:
        main = parts.main_place(components)
        return {k: (None if n == main else k) for n, (k, _) in enumerate(parts.keyed(components))}

    old, new = places(before), places(after)
    if not old or not new:
        return
    moves = {key: target for key, target in moves.items() if key in old}
    steps: list[tuple[str | None, str | None]] = []
    claimed = {target for key, target in moves.items() if key != target}
    for key, place in old.items():
        target = moves.get(key, key)
        gone = key not in moves and (key in claimed or key not in new)
        if gone and (place is None or key in claimed):
            # it is not in the set any more, and another piece has its name or is the main one now
            steps.append((place, f"{key} (before)"))
        elif target in new and new[target] != place:
            steps.append((place, new[target]))
    for n, (source, _) in enumerate(steps):  # through a name nobody has: two pieces may change places
        for model in OF_A_PIECE:
            db.execute(_all_of(model, product_id, source).values(piece=f"~{n}"))
    for n, (_, target) in enumerate(steps):
        if target is not None and target.endswith(" (before)"):  # nothing of it is chosen any more
            db.execute(_all_of(ProductPicture, product_id, f"~{n}").values(chosen=False, chosen_by=None))
        for model in OF_A_PIECE:
            db.execute(_all_of(model, product_id, f"~{n}").values(piece=target))
    if steps:
        db.flush()
        db.expire_all()


def back_to(current: Any, store: Any) -> dict[str, str]:
    """Which piece of the store's list each piece of ours is, when it got another name: the one in the same place, else the
    one of the same size."""
    ours, theirs = parts.keyed(current), parts.keyed(store)
    names, free = {k for k, _ in theirs}, {k for k, _ in theirs} - {k for k, _ in ours}
    moves: dict[str, str] = {}
    for n, (key, part) in enumerate(ours):
        if key in names:
            continue
        same_place = [theirs[n][0]] if n < len(theirs) else []
        same_size = [k for k, p in theirs if parts.size_cm(p) is not None and parts.size_cm(p) == parts.size_cm(part)]
        target = next((k for k in (*same_place, *same_size) if k in free), None)
        if target is not None:
            moves[key] = target
            free.discard(target)
    return moves


def _all_of(model: Any, product_id: int, piece: str | None):
    return update(model).where(model.product_id == product_id, model.piece.is_not_distinct_from(piece)).execution_options(
        synchronize_session=False)  # fmt: skip


def to_review(db: Session, product_ids: list[int]) -> list[tuple[int, str]]:
    """Pieces with a model that waits for a person."""
    rows = db.execute(select(Asset.product_id, Asset.piece).where(Asset.product_id.in_(product_ids), Asset.piece.is_not(None),
                                                                  Asset.status == "in_review").distinct())  # fmt: skip
    return sorted((p, k) for p, k in rows)
