"""Sizes as people write them: "188", "188 cm", "74 in", 6'2", "6 ft 2 1/2 in". Exact decimals, kept in cm to one place."""

from __future__ import annotations

import re
from decimal import Decimal, localcontext

_NUMBER = r"\d{1,5}(?:[.,]\d{1,4})?"
_FRACTION = r"(?:\s+(\d{1,2})\s*/\s*(\d{1,2}))?"
_FEET = re.compile(rf"^({_NUMBER})\s*(?:'|’|′|ft|feet|foot)\s*(?:-\s*)?(?:({_NUMBER}){_FRACTION}\s*(?:\"|”|″|''|in|inch|inches)?)?$", re.I)
_INCHES = re.compile(rf"^({_NUMBER}){_FRACTION}\s*(?:\"|”|″|''|in|inch|inches)$", re.I)
_METRIC = re.compile(rf"^({_NUMBER})\s*(mm|cm|m)?$", re.I)
_TO_CM = {"mm": Decimal("0.1"), "cm": Decimal(1), "m": Decimal(100)}
INCH = Decimal("2.54")
MOST_CM = Decimal(1000)


def to_cm(text: object) -> Decimal:
    """The length in centimetres, to 0.1. A bare number is centimetres. ValueError says what is wrong."""
    raw = str(text).strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    with localcontext() as ctx:
        ctx.prec = 28
        if m := _FEET.match(raw):
            inches = _decimal(m[1]) * 12 + (_decimal(m[2]) if m[2] else 0) + _part(m[3], m[4])
            cm = inches * INCH
        elif m := _INCHES.match(raw):
            cm = (_decimal(m[1]) + _part(m[2], m[3])) * INCH
        elif m := _METRIC.match(raw):
            cm = _decimal(m[1]) * _TO_CM[(m[2] or "cm").lower()]
        else:
            raise ValueError(f"“{raw[:40]}” is not a length. Write it like 188 cm, 74 in or 6 ft 2 in.")
        if not 0 < cm <= MOST_CM:
            raise ValueError("A length is more than 0 and at most 10 m")
        cm = cm.quantize(Decimal("0.1"))
        if cm <= 0:
            raise ValueError("A length is at least 1 mm")
        return cm


def _decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", "."))


def _part(top: str | None, bottom: str | None) -> Decimal:
    if not top:
        return Decimal(0)
    if int(bottom) == 0:
        raise ValueError("A fraction cannot be divided by 0")
    return Decimal(top) / Decimal(bottom)
