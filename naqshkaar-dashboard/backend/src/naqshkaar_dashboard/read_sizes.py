"""Reads the sizes that are drawn in a store's picture. RapidOCR (Apache 2.0, its models are in the package) on this
computer's processor: nothing leaves it.

It only finds text. Which number is the width, which the depth and which the height is said by the person who looks at the
picture: an arrow beside a number means nothing to a program, and a wrong size is worse than none.
"""

from __future__ import annotations

import re
import threading
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from PIL import Image

from naqshkaar_dashboard import lengths

MOST_PX = 1600  # drawn numbers are large enough at this size
_NUMBER = re.compile(r"\d")
_BARE = re.compile(r"\d{1,4}(?:[.,]\d{1,2})?")
_AXIS_BEFORE = re.compile(r"^(?:[WDHL]|width|depth|height|length)\s*[:=]?\s*(?=\d)", re.I)
_AXIS_AFTER = re.compile(r"(\d|\"|'|in|inch|inches|cm|mm|ft|feet)\s*\(?(?:[WDHL]|width|depth|height|length)\)?$", re.I)
_lock = threading.Lock()
_reader: Any = None


class NotInstalled(Exception):
    """The text reader is not on this computer."""


@dataclass
class Found:
    text: str  # as it stands in the picture
    cm: str | None  # None: the picture gives no unit, the person says it
    number: str | None  # the bare number, when there is no unit
    box: tuple[float, float, float, float]  # left, top, width, height as shares of the picture
    sure: float


def _engine() -> Any:
    global _reader
    if _reader is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise NotInstalled("The text reader is not installed: in naqshkaar-dashboard/backend run "
                               "“uv pip install --python .venv/Scripts/python.exe -e .”") from exc  # fmt: skip
        _reader = RapidOCR()
    return _reader


def meaning(text: str) -> tuple[str | None, str | None]:
    """("195.1", None) for "76.8 inches" and for "W: 76.8 in", (None, "76.8") for "76.8" or "76.8 W": the unit is not said.
    (None, None) for a text that is not one size."""
    clean = text.translate(str.maketrans({"”": '"', "“": '"', "″": '"', "’": "'", "′": "'"}))
    clean = _AXIS_BEFORE.sub("", " ".join(clean.split()).strip(" .:;-"))
    clean = _AXIS_AFTER.sub(r"\1", clean).strip()
    if _BARE.fullmatch(clean):
        return None, clean.replace(",", ".")
    try:
        return format(lengths.to_cm(clean), "f"), None
    except ValueError:
        return None, None


def read(img: Image.Image) -> list[Found]:
    """Every text with a number in it, from the top left."""
    small = img.convert("RGB")
    small.thumbnail((MOST_PX, MOST_PX))
    with _lock:
        found, _ = _engine()(np.asarray(small)[:, :, ::-1])
    out = []
    for corners, text, sure in found or []:
        if not _NUMBER.search(text):
            continue
        xs, ys = [c[0] / small.width for c in corners], [c[1] / small.height for c in corners]
        cm, number = meaning(text)
        out.append(Found(text.strip(), cm, number, (round(min(xs), 4), round(min(ys), 4), round(max(xs) - min(xs), 4),
                                                    round(max(ys) - min(ys), 4)), round(float(sure), 2)))  # fmt: skip
    return sorted(out, key=lambda f: (round(f.box[1], 1), f.box[0]))


def as_json(found: list[Found]) -> list[dict[str, Any]]:
    return [asdict(f) for f in found]
