"""Pictures and models a person brings. What a file is, is decided by its content, never by its name.

A picture is read, turned upright and written again: nothing but its pixels is kept, so no place, no camera and no name
is left in it. Files get random names of ours; the person's file name is only shown.
"""

from __future__ import annotations

import hashlib
import io
import uuid
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout, mesh
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import Asset, ProductPicture
from naqshkaar_dashboard.services import history, pictures
from naqshkaar_dashboard.services.jobs import JobError, get_product
from naqshkaar_dashboard.storage import Storage

FORMATS = {"JPEG": "JPG", "PNG": "PNG", "WEBP": "WebP"}
MOST_PIXELS = 60_000_000
MOST_PICTURES = 40  # of one product


def file_name(name: str | None) -> str:
    """What the person called it, to show. Never used as a path."""
    last = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(c for c in last if c.isprintable())[:120] or "picture"


def clean_picture(data: bytes) -> tuple[bytes, tuple[int, int]]:
    """The same picture without anything beside its pixels."""
    limit = get_settings().max_input_image_mb
    if len(data) > limit * 1024 * 1024:
        raise JobError(f"The picture is larger than {limit} MB", 413)
    try:
        with Image.open(io.BytesIO(data), formats=list(FORMATS)) as img:
            if img.width * img.height > MOST_PIXELS:
                raise JobError(f"The picture has more than {MOST_PIXELS // 1_000_000} megapixels", 413)
            kind = img.format
            img.load()
            img = ImageOps.exif_transpose(img)
            see_through = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
            img = img.convert("RGBA" if see_through else "RGB")
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise JobError("This is not a picture we can use: JPG, PNG or WebP") from exc
    if min(img.size) < 200:
        raise JobError(f"The picture is too small ({img.width} x {img.height} pixels)")
    # new pixels only: PIL would carry an ICC profile or comments over from the opened file
    plain = Image.frombytes(img.mode, img.size, img.tobytes())
    out = io.BytesIO()
    if kind == "JPEG":
        plain.save(out, "JPEG", quality=95, subsampling=0)
    else:
        plain.save(out, "PNG", compress_level=3)
    return out.getvalue(), plain.size


def add_picture(db: Session, storage: Storage, product_id: int, data: bytes, name: str | None, by: str,
                piece: str | None = None) -> ProductPicture:  # fmt: skip
    product = get_product(db, product_id, piece)
    if product is None:
        raise JobError(f"No product with id {product_id}", 404)
    count = db.scalar(select(func.count()).select_from(ProductPicture).where(ProductPicture.product_id == product_id))
    if count >= MOST_PICTURES:
        raise JobError(f"A product has at most {MOST_PICTURES} pictures: put some in the bin first", 409)
    clean, size = clean_picture(data)
    digest = hashlib.sha256(clean).hexdigest()
    same = db.scalar(select(ProductPicture).where(ProductPicture.product_id == product_id, ProductPicture.sha256 == digest).limit(1))
    if same is not None:
        raise JobError("This picture is here already", 409)
    token = uuid.uuid4().hex
    path = f"pictures/up-{token}"
    storage.write(path, clean)
    last = db.scalar(select(func.max(ProductPicture.position)).where(ProductPicture.product_id == product_id))
    img = cutout.open_picture(clean)
    scores = cutout.judge(img)
    made_by_ai = cutout.says_ai(data)  # asked of the file as it came: what we keep says nothing any more
    if made_by_ai:
        scores["file_says_ai"] = 1.0
    picture = ProductPicture(
        product_id=product_id, piece=piece, source_url=f"upload:{token}", position=(last if last is not None else -1) + 1, listed=True,
        stored_path=path, sha256=digest, width_px=size[0], height_px=size[1], scores=scores, score=scores["total"],
        cutout_meta={}, chosen=False, confirmed={}, origin="upload", file_name=file_name(name), added_by=by,
        ai_mark="named" if made_by_ai else None,
    )  # fmt: skip
    db.add(picture)
    db.flush()
    if img.mode == "RGBA":  # transparent already: it is its own cut-out
        pictures.cut_out(db, storage, _NoRemover(), [picture])
    if pictures.chosen(db, product_id, piece) is None:
        pictures.set_chosen(db, picture, by)
    history.note(db, by, "picture_added", product_id=product_id, ref=picture.id, title=product["title"],
                 after={"file": picture.file_name, "size": list(size)})  # fmt: skip
    return picture


class _NoRemover:
    name, licence = "none", "none"

    def masks(self, files):  # pragma: no cover - only transparent pictures come here
        raise RuntimeError("this picture has a background")


def add_model(db: Session, storage: Storage, product_id: int, data: bytes, name: str | None, by: str,
              more: dict[str, Any] | None = None, piece: str | None = None) -> Asset:  # fmt: skip
    """A GLB a person brings. It waits for the same checks as a generated one: fitted to the listed size, its file for the
    app made, then Review."""
    product = get_product(db, product_id, piece)
    if product is None:
        raise JobError(f"No product with id {product_id}", 404)
    limit = get_settings().max_mesh_upload_mb
    if len(data) > limit * 1024 * 1024:
        raise JobError(f"The file is larger than {limit} MB", 413)
    try:
        gltf, _ = mesh.read_glb(data)
    except (ValueError, KeyError, UnicodeDecodeError, RecursionError) as exc:
        raise JobError(f"This is not a GLB file we can use: {exc}") from exc
    if not isinstance(gltf, dict) or not gltf.get("meshes"):
        raise JobError("There is no 3D shape in this file")
    outside = mesh.external_resources(gltf)
    if outside:
        raise JobError("The file needs other files that are not in it: " + "; ".join(outside)[:300])
    asset_id = uuid.uuid4()
    path = f"assets/{asset_id}.glb"
    storage.write(path, data)
    asset = Asset(
        id=asset_id, product_id=product_id, piece=piece, engine_code="upload", status="received", glb_path=path, size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(), candidate=0, target_width_cm=product["width_cm"],
        target_depth_cm=product["depth_cm"], target_height_cm=product["height_cm"],
        runtime_meta={"file_name": file_name(name)}, worker_scores={}, metrics={}, uploaded_by=by, **(more or {}),
    )  # fmt: skip
    db.add(asset)
    db.flush()
    history.note(db, by, "model_uploaded", product_id=product_id, ref=asset_id, title=product["title"],
                 after={"file": file_name(name), "bytes": len(data)})  # fmt: skip
    return asset
