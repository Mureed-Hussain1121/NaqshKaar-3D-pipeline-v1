"""One PDF to look at before GPU time is spent: every product's original picture, its cut-out, name and size."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout
from naqshkaar_dashboard.models import ProductPicture
from naqshkaar_dashboard.services import flow, questions
from naqshkaar_dashboard.storage import Storage

PAGE = (1754, 1240)  # A4 on its side at 150 dots per inch
COLUMNS, ROWS = 2, 3
PHOTO = 330
INK, GREY, RED = (25, 25, 25), (110, 110, 110), (180, 40, 20)


def _font(size: int) -> ImageFont.ImageFont:
    return ImageFont.load_default(size)


def _checks(size: tuple[int, int], step: int = 15) -> Image.Image:
    """A checked ground, so that white furniture and holes in the cut-out show."""
    out = Image.new("RGB", size, (205, 214, 224))
    draw = ImageDraw.Draw(out)
    for y in range(0, size[1], step):
        for x in range(step if (y // step) % 2 else 0, size[0], 2 * step):
            draw.rectangle((x, y, x + step - 1, y + step - 1), fill=(176, 188, 202))
    return out


def _fit(img: Image.Image) -> Image.Image:
    ground = _checks((PHOTO, PHOTO)) if img.mode == "RGBA" else Image.new("RGB", (PHOTO, PHOTO), (240, 240, 240))
    img = img.copy()
    img.thumbnail((PHOTO, PHOTO), Image.Resampling.LANCZOS)
    at = ((PHOTO - img.width) // 2, (PHOTO - img.height) // 2)
    ground.paste(img, at, img if img.mode == "RGBA" else None)
    return ground


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, width: int, lines: int) -> list[str]:
    out, line = [], ""
    for word in text.split():
        longer = f"{line} {word}".strip()
        if draw.textlength(longer, font=font) > width and line:
            out.append(line)
            line = word
        else:
            line = longer
    out.append(line)
    return out[:lines]


def pages(db: Session, storage: Storage, product_ids: list[int]) -> list[Image.Image]:
    found = flow.load(db, product_ids)
    per_page, out = COLUMNS * ROWS, []
    for start in range(0, len(found), per_page):
        page = Image.new("RGB", PAGE, "white")
        draw = ImageDraw.Draw(page)
        number = f"Page {start // per_page + 1} of {-(-len(found) // per_page)}"
        draw.text((40, 20), "Products to model: the store's picture (left) and what the GPU gets (right)", INK, _font(22))
        draw.text((PAGE[0] - 190, 22), number, GREY, _font(20))
        for n, f in enumerate(found[start : start + per_page]):
            x, y = 40 + (n % COLUMNS) * 850, 70 + (n // COLUMNS) * 385
            _cell(page, draw, storage, f, start + n + 1, x, y)
        out.append(page)
    return out


def _cell(page: Image.Image, draw: ImageDraw.ImageDraw, storage: Storage, f: flow.Facts, number: int, x: int, y: int) -> None:
    p = f.product
    picture: ProductPicture | None = next((q for q in f.pictures if q.chosen), None)
    for n, path in enumerate((picture.stored_path, picture.cutout_path) if picture else ()):
        if path and storage.exists(path):
            img = cutout.open_picture(storage.path(path).read_bytes())  # transparent ones stay so, in every format
            page.paste(_fit(img), (x + n * (PHOTO + 6), y))
    left, top = x + 2 * PHOTO + 18, y
    draw.text((left, top), f"{number}.  #{p['id']}", GREY, _font(18))
    top += 28
    for line in _wrap(draw, p["title"], _font(19), 150, 6):
        draw.text((left, top), line, INK, _font(19))
        top += 24
    top += 8
    for label, key in (("W", "width_cm"), ("D", "depth_cm"), ("H", "height_cm")):
        draw.text((left, top), f"{label} {p[key]} cm", INK, _font(18))
        top += 23
    size = f"{picture.width_px} x {picture.height_px} px" if picture else "no picture"
    for line in (f"PKR {p['price']:,.0f}", size):
        draw.text((left, top + 6), line, GREY, _font(16))
        top += 21
    kind = {"named": "AI picture", "probable": "probably AI"}.get(picture.ai_mark or "", "") if picture else ""
    if not kind and picture and (picture.scores or {}).get("plain", 1.0) < questions.PLAIN_ENOUGH:
        kind = "room scene"
    by_hand = "Outline corrected by hand." if picture and (picture.cutout_meta or {}).get("edited_by") else ""
    for line in _wrap(draw, " ".join(filter(None, [kind, by_hand, *f.problems(picture)])), _font(14), 155, 7):
        draw.text((left, top + 10), line, RED, _font(14))
        top += 17


def write(db: Session, storage: Storage, product_ids: list[int], target: Path) -> int:
    """Save the PDF and return its number of pages."""
    made = pages(db, storage, product_ids)
    if not made:
        raise ValueError("No products to show")
    target.parent.mkdir(parents=True, exist_ok=True)
    made[0].save(target, "PDF", resolution=150, save_all=True, append_images=made[1:])
    return len(made)
