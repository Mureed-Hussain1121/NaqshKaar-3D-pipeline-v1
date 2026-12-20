"""From where was the photo taken, and does the model look like it from there?

Pure and on the CPU, a few seconds per model: points spread over the surface (`quality.sample`) are projected for many
camera angles, and the outline they fill is laid over the outline of the cut-out. The angle where the two cover each other
best is the photo's. How much they cover (0 to 1) is the model's "looks like the photo" number. It puts candidates in
order and warns a person; it never approves anything.

Camera: `azimuth` 0 is straight in front (the front faces +Z), positive to the model's left hand, seen from +X;
`elevation` is up from the floor; `fov` the angle of view. Distances do not matter: the outlines are laid over each other
by their size and place.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage

from naqshkaar_dashboard.quality import Surface

GRID = 96  # cells along the longer side of the cut-out, for the search
FINE = 200  # and for the last steps and the number itself
FRONT = 50.0  # degrees to either side that still show the front
CLEARLY = 0.04  # another side has to cover this much more before anything is said about it


@dataclass(frozen=True)
class View:
    azimuth: float
    elevation: float
    fov: float  # degrees across the model; small = far away


@dataclass(frozen=True)
class Match:
    view: View
    overlap: float  # 0..1, intersection over union of the two outlines
    frame: tuple[float, float, float]  # x, y and scale: where a projected point falls in the cut-out (see `place`)
    elsewhere: float | None = None  # an azimuth at the side or behind that fits the photo clearly better

    def as_json(self) -> dict[str, Any]:
        return {"overlap": round(self.overlap, 3), "frame": [round(v, 5) for v in self.frame],
                "elsewhere": None if self.elsewhere is None else round(self.elsewhere),
                **{k: round(v, 1) for k, v in asdict(self.view).items()}}  # fmt: skip


def _towards(view: View) -> np.ndarray:
    """The direction from the model to the camera."""
    a, e = np.radians(view.azimuth), np.radians(view.elevation)
    return np.array([np.sin(a) * np.cos(e), np.sin(e), np.cos(a) * np.cos(e)])


def project(points: np.ndarray, view: View) -> tuple[np.ndarray, np.ndarray]:
    """Where each point is seen (x to the right, y down, no unit) and how far it is from the camera."""
    low, high = points.min(axis=0), points.max(axis=0)
    centre, radius = (low + high) / 2, float(np.linalg.norm(high - low)) / 2
    back, a = _towards(view), np.radians(view.azimuth)
    right = np.array([np.cos(a), 0.0, -np.sin(a)])
    up = np.cross(back, right)
    p = points - centre
    distance = radius / np.sin(np.radians(max(view.fov, 1.0)) / 2)
    depth = distance - p @ back
    return np.stack([p @ right, -(p @ up)], axis=1) * (distance / depth)[:, None], depth


def outline(cutout_rgba: Image.Image, size: int) -> np.ndarray:
    """The cut-out's outline, cut to the product, its longer side `size` cells."""
    alpha = cutout_rgba.getchannel("A")
    box = alpha.point(lambda v: 255 if v > 127 else 0).getbbox()
    if box is None:
        raise ValueError("the cut-out is empty")
    alpha = alpha.crop(box)
    scale = size / max(alpha.size)
    shape = max(1, round(alpha.width * scale)), max(1, round(alpha.height * scale))
    return np.asarray(alpha.resize(shape, Image.Resampling.BOX)) > 127


def place(xy: np.ndarray, frame: tuple[float, float, float]) -> np.ndarray:
    """Projected points in the cut-out, as shares of its longer side from the top left corner."""
    return xy * frame[2] + np.array(frame[:2])


def _cover(xy: np.ndarray, shape: tuple[int, int], frame: tuple[float, float, float]) -> np.ndarray:
    """The cells the points fill, with a border around the cut-out so that nothing that sticks out is forgotten."""
    size, pad = max(shape), max(shape) // 4
    cells = np.floor(place(xy, frame) * size).astype(int) + pad
    h, w = shape[0] + 2 * pad, shape[1] + 2 * pad
    inside = (cells >= 0).all(axis=1) & (cells[:, 0] < w) & (cells[:, 1] < h)
    grid = np.zeros(h * w, bool)
    grid[cells[inside, 1] * w + cells[inside, 0]] = True
    # points leave pinholes: close those of one cell, keep the real gaps between legs
    return ndimage.binary_closing(grid.reshape(h, w), np.ones((2, 2), bool)), (~inside).sum() / max(1, len(cells))


def _fitted(xy: np.ndarray, shape: tuple[int, int]) -> tuple[float, float, float]:
    """Lay the box of the points over the box of the cut-out: same middle, same size on average of both sides."""
    low, high = xy.min(axis=0), xy.max(axis=0)
    wanted = np.array([shape[1], shape[0]]) / max(shape)
    span = np.maximum(high - low, 1e-9)
    scale = float(np.sqrt(np.prod(wanted / span)))
    x, y = wanted / 2 - (low + high) / 2 * scale
    return float(x), float(y), scale


def _overlap(xy: np.ndarray, target: np.ndarray, frame: tuple[float, float, float]) -> float:
    mine, outside = _cover(xy, target.shape, frame)
    pad = max(target.shape) // 4
    theirs = np.pad(target, pad)
    return float((mine & theirs).sum() / max(1, (mine | theirs).sum())) * (1 - outside)


def find(surface: Surface, cutout_rgba: Image.Image) -> Match:
    """The camera angle whose outline covers the cut-out's best.

    Store photos show the front, and the model's front faces +Z by now: only views of the front are taken. When another
    side fits clearly better, that is said as well (`elsewhere`): the model may stand the wrong way round.
    """
    points = surface.points
    few = points[:: max(1, len(points) // 14_000)]
    rough = outline(cutout_rgba, GRID)

    def covers(view: View) -> float:
        xy = project(few, view)[0]
        return _overlap(xy, rough, _fitted(xy, rough.shape))

    def climb(views: list[View], starts: int, inside: Callable[[float], bool],
              score: Callable[[View], float]) -> list[tuple[float, View]]:  # fmt: skip
        best = []
        for value, view in sorted(((score(v), v) for v in views), key=lambda t: -t[0])[:starts]:
            step = 8.0
            while step >= 2:
                near = [View(_wrap(view.azimuth + a * step), float(np.clip(view.elevation + e * step, -5, 85)), view.fov)
                        for a in (-1, 0, 1) for e in (-1, 0, 1) if a or e]  # fmt: skip
                near += [View(view.azimuth, view.elevation, f) for f in (view.fov * 0.7, view.fov * 1.4) if 5 <= f <= 75]
                better = max(((score(v), v) for v in near if inside(v.azimuth)), key=lambda t: t[0])
                if better[0] > value + 1e-4:
                    value, view = better
                else:
                    step /= 2
            best.append((value, view))
        return sorted(best, key=lambda t: -t[0])

    tilts = [(e, f) for e in (2, 12, 25, 40) for f in (15, 40)]
    front = climb([View(a, e, f) for a in range(-45, 46, 15) for e, f in tilts], 6,
                  lambda a: abs(a) <= FRONT, lambda v: covers(v) - _unlikely(v))  # fmt: skip
    behind = climb([View(a, e, f) for a in range(60, 301, 30) for e, f in tilts[::2]], 2,
                   lambda a: abs(a) > FRONT, covers)  # fmt: skip
    fine = outline(cutout_rgba, FINE)
    last = [_last_steps(points, fine, view) for _, view in front[:3]]
    match = max(last, key=lambda m: m.overlap - _unlikely(m.view) + 0.15 * _looks(surface, cutout_rgba, m))
    other = behind[0] if behind[0][0] > max(covers(view) for _, view in front) + CLEARLY else None
    return Match(match.view, match.overlap, match.frame, other[1].azimuth if other else None)


def _unlikely(view: View) -> float:
    """A wardrobe has the outline of a box from many sides; shops photograph the front, at most half turned, and not from the ceiling."""
    return 0.002 * max(0.0, abs(_wrap(view.azimuth)) - 30) + 0.005 * max(0.0, view.elevation - 35)


def _wrap(azimuth: float) -> float:
    return (azimuth + 180) % 360 - 180


def _last_steps(points: np.ndarray, target: np.ndarray, view: View) -> Match:
    def value(v: View) -> tuple[float, tuple[float, float, float]]:
        xy = project(points, v)[0]
        frame = _fitted(xy, target.shape)
        return _overlap(xy, target, frame), frame

    best, frame = value(view)
    for step in (1.5, 0.7):
        for _ in range(4):
            near = [View(view.azimuth + a * step, view.elevation + e * step, view.fov)
                    for a, e in ((-1, 0), (1, 0), (0, -1), (0, 1))]  # fmt: skip
            results = [(value(v), v) for v in near]
            (found, its_frame), v = max(results, key=lambda r: r[0][0])
            if found <= best + 1e-4:
                break
            best, frame, view = found, its_frame, v
    # the last word on size and place: the boxes can be fooled by one thin leg
    xy = project(points, view)[0]
    for change in (0.02, 0.008):
        for _ in range(6):
            x, y, s = frame
            near_frames = [(x + change, y, s), (x - change, y, s), (x, y + change, s), (x, y - change, s),
                           (x, y, s * (1 + change)), (x, y, s * (1 - change))]  # fmt: skip
            found, its_frame = max((( _overlap(xy, target, f), f) for f in near_frames), key=lambda r: r[0])
            if found <= best + 1e-4:
                break
            best, frame = found, its_frame
    return Match(view, best, frame)


def visible(surface: Surface, match: Match, size: int, slack: float = 0.02) -> tuple[np.ndarray, np.ndarray]:
    """Which points the camera sees (they face it, and none is in front of them), and the cell of each in a picture
    `size` cells long."""
    points = surface.points
    xy, depth = project(points, match.view)
    cells = np.floor(place(xy, match.frame) * size).astype(int)
    key = cells[:, 1] * 100_003 + cells[:, 0]
    _, which = np.unique(key, return_inverse=True)
    nearest = np.full(which.max() + 1, np.inf)
    np.minimum.at(nearest, which, depth)
    radius = float(np.linalg.norm(np.ptp(points, axis=0))) / 2
    facing = surface.normals @ _towards(match.view) > 0.02
    return facing & (depth <= nearest[which] + slack * radius), cells


def _looks(surface: Surface, cutout_rgba: Image.Image, match: Match) -> float:
    """How alike the light and dark places are, -1..1: the front of a wardrobe and its back have the same outline."""
    size = 48
    seen, cells = visible(surface, match, size, 0.05)
    photo = _photo(cutout_rgba, size)
    h, w = photo.shape[:2]
    ok = seen & (cells >= 0).all(axis=1) & (cells[:, 0] < w) & (cells[:, 1] < h)
    index = cells[ok, 1] * w + cells[ok, 0]
    count = np.bincount(index, minlength=h * w)
    grey = surface.colour[ok] @ np.array([0.299, 0.587, 0.114])
    mine = np.bincount(index, weights=grey, minlength=h * w) / np.maximum(count, 1)
    both = (count > 0) & (photo[..., 3].ravel() > 200)
    if both.sum() < 50:
        return 0.0
    a, b = mine[both], (photo[..., :3] @ np.array([0.299, 0.587, 0.114])).ravel()[both]
    if a.std() < 2 or b.std() < 2:  # one plain colour says nothing
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def _photo(cutout_rgba: Image.Image, size: int) -> np.ndarray:
    """The cut-out cut to the product, its longer side `size` pixels."""
    box = cutout_rgba.getchannel("A").point(lambda v: 255 if v > 127 else 0).getbbox()
    cut = cutout_rgba.crop(box)
    scale = size / max(cut.size)
    return np.asarray(cut.resize((max(1, round(cut.width * scale)), max(1, round(cut.height * scale))), Image.Resampling.BOX),
                      dtype=float)  # fmt: skip


def photo(cutout_rgba: Image.Image, size: int) -> Image.Image:
    """The cut-out as `draw` frames the model."""
    return Image.fromarray(_photo(cutout_rgba, size).round().astype(np.uint8), "RGBA")


def beside(tiles: list[Image.Image], side: int) -> Image.Image:
    """Pictures next to each other on white, each in a square of its own, all framed alike."""
    strip = Image.new("RGB", (side * len(tiles), side), "white")
    top = (side - min(side, max(t.height for t in tiles))) // 2
    for n, tile in enumerate(tiles):
        tile = tile.crop((0, 0, min(side, tile.width), min(side, tile.height)))
        strip.paste(tile, (n * side, top), tile)
    return strip


def draw(surface: Surface, match: Match, size: int, colour: np.ndarray | None = None) -> Image.Image:
    """The model from the photo's angle in about the app's light, framed like the cut-out. Transparent around it."""
    n = surface.normals
    light = 0.86 + 0.14 * np.maximum(n[:, 1], 0) + 0.06 * n[:, 2] - 0.02 * np.abs(n[:, 0]) - 0.12 * np.maximum(-n[:, 1], 0)
    shade = np.clip((surface.colour if colour is None else colour) * light[:, None], 0, 255)
    xy, depth = project(surface.points, match.view)
    at = place(xy, match.frame)
    w, h = (int(np.ceil(v * size)) + 1 for v in np.minimum(at.max(axis=0), 1.3))
    cells = np.floor(at * size).astype(int)
    ok = (cells >= 0).all(axis=1) & (cells[:, 0] < w) & (cells[:, 1] < h)
    solid = np.zeros((h, w), bool)
    solid[cells[ok, 1], cells[ok, 0]] = True
    solid = ndimage.binary_closing(np.pad(solid, 3), np.ones((3, 3), bool), iterations=2)[3:-3, 3:-3]
    front = ok & (n @ _towards(match.view) > 0)  # not the inner side of a hollow model, a hair behind the outer one
    if front.sum() > 0.2 * ok.sum():
        ok = front
    index, depth, shade = cells[ok, 1] * w + cells[ok, 0], depth[ok], shade[ok]
    nearest = np.full(h * w, np.inf)
    np.minimum.at(nearest, index, depth)
    slack = 0.01 * float(np.linalg.norm(np.ptp(surface.points, axis=0)))
    top = depth <= nearest[index] + slack
    count = np.bincount(index[top], minlength=h * w)
    picture = np.stack([np.bincount(index[top], weights=shade[top, c], minlength=h * w) for c in range(3)], axis=1)
    picture = (picture / np.maximum(count, 1)[:, None]).reshape(h, w, 3)
    filled = count.reshape(h, w) > 0
    # where no point of the front landed, something from behind shows through: far behind most of its neighbours
    far = np.where(filled, nearest.reshape(h, w), np.nanmax(depth))
    through = filled & (far > ndimage.percentile_filter(far, 35, size=5) + 1.2 * slack)
    _, use = ndimage.distance_transform_edt(~filled | through, return_indices=True)
    return Image.fromarray(np.dstack([picture[tuple(use)], solid * 255]).round().astype(np.uint8), "RGBA")
