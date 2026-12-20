"""The cut-out as the model wants it: the product as large as possible in the picture, with clean edges.

TRELLIS.2 makes a picture 1024 pixels first and cuts it to the product afterwards, so a margin around the product costs
detail. Here the order is the other way round: cut tightly at full resolution, then resize once.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

SOLID = 0.8  # more opaque than this belongs to the product (TRELLIS.2's own rule)


def clean_edges(rgba: Image.Image, reach: float = 2.0) -> Image.Image:
    """Half transparent pixels carry the colour of the photo's background, a white fringe on a dark sofa. Give them the
    colour of the product right beside them. Opaque pixels and the transparency itself stay exactly as they are."""
    from scipy.ndimage import gaussian_filter

    data = np.asarray(rgba.convert("RGBA")).astype(np.float32)
    alpha = data[..., 3]
    edge = (alpha > 0) & (alpha < 250)
    if not edge.any():
        return rgba
    solid = (alpha >= 250).astype(np.float32)
    weight = gaussian_filter(solid, reach)
    for channel in range(3):
        near = gaussian_filter(data[..., channel] * solid, reach) / np.maximum(weight, 1e-6)
        data[..., channel] = np.where(edge & (weight > 1e-3), near, data[..., channel])
    return Image.fromarray(data.round().clip(0, 255).astype(np.uint8), "RGBA")


def prepare(cutout: Image.Image, size: int = 1024) -> Image.Image:
    """The product on black, centred in a square, as large as it goes: what TRELLIS.2 conditions on."""
    rgba = cutout.convert("RGBA")
    solid = np.argwhere(np.asarray(rgba.getchannel("A")) > SOLID * 255)
    if len(solid) == 0:
        raise ValueError("the cut-out is empty: nothing in it is opaque")
    (top, left), (bottom, right) = solid.min(axis=0), solid.max(axis=0) + 1
    side = int(max(right - left, bottom - top))
    x, y = int(left - (side - (right - left)) // 2), int(top - (side - (bottom - top)) // 2)
    square = clean_edges(rgba.crop((x, y, x + side, y + side)))  # outside the picture is transparent
    data = np.asarray(square).astype(np.float32) / 255
    black = Image.fromarray((data[..., :3] * data[..., 3:4] * 255).round().astype(np.uint8), "RGB")
    if side > size:
        black = black.resize((size, size), Image.Resampling.LANCZOS)
    return black
