"""Fetch a store picture and turn it into the PNG an engine receives.

Pictures are copied when a job is CREATED, not when a worker runs it: the store may change or
remove a picture at any time, and a retried job must get exactly the same input.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError


class ImageFetchError(Exception):
    """The picture could not be downloaded or is not a usable image. `status`: the store's answer, if any."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class PreparedImage:
    png: bytes
    width: int
    height: int
    sha256: str


def fetch(url: str, client: httpx.Client, max_bytes: int) -> bytes:
    try:
        with client.stream("GET", url) as response:
            if response.status_code != 200:
                raise ImageFetchError(
                    f"{url} answered HTTP {response.status_code}", response.status_code
                )
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise ImageFetchError(f"{url} is larger than {max_bytes // (1024 * 1024)} MB")
                chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise ImageFetchError(f"could not download {url}: {exc}") from exc
    return b"".join(chunks)


def to_png(data: bytes) -> PreparedImage:
    """Any common image format -> PNG, upright (EXIF rotation applied), transparency kept."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            img = ImageOps.exif_transpose(img)
            has_alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            )
            img = img.convert("RGBA" if has_alpha else "RGB")
            out = io.BytesIO()
            img.save(out, format="PNG")
            width, height = img.size
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageFetchError(f"not a usable image: {exc}") from exc
    png = out.getvalue()
    return PreparedImage(png, width, height, hashlib.sha256(png).hexdigest())


def to_webp(data: bytes, max_side: int = 800, quality: int = 85) -> bytes:
    """A thumbnail: upright, longest side at most `max_side` pixels, WebP."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")
            img.thumbnail((max_side, max_side))
            out = io.BytesIO()
            img.save(out, format="WEBP", quality=quality, method=4)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageFetchError(f"not a usable image: {exc}") from exc
    return out.getvalue()
