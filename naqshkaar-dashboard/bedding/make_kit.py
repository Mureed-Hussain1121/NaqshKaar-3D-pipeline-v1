"""Makes the bedding kit: a duvet for each bed width, a pillow and a mattress, with real folds. Run once; the result is in
the repository, so nobody needs to run it again.

    python make_kit.py [--linen rough_linen_diff_1k.jpg]

Only numpy (and Pillow for the fabric). A small cloth simulation (position based dynamics): cloth is a grid of points that
keep their distance to their neighbours.

  * Duvet: a sheet a little larger than it has to be falls on a rounded mattress and settles, held by friction. That gives
    the soft creases on top and the folds at the sides and the corners. It then gets a few centimetres of filling, a rounded
    hem all around, and its head end is folded back.
  * Pillow: two sheets sewn together at the edge and blown up with pressure, which gives the pinched corners and the creases
    along the seam.

Units are metres. The duvet's frame: x across the bed with 0 in the middle, y up with 0 on top of the mattress, z towards the
foot with 0 at the duvet's head end. The fabric is "Rough Linen" from Poly Haven (CC0), made neutral so that any colour can be
laid over it.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "backend" / "src" / "naqshkaar_dashboard" / "bedding"
WIDTHS = {"single": 1.0, "double": 1.37, "queen": 1.52, "king": 1.83}  # of the mattress
COVERS = 1.42  # the length of the mattress under the duvet
DROP = 0.30  # it hangs this far down at the sides and the foot
FILLING = 0.032
ROUND = 0.045  # radius of the mattress's upper edge


def springs(rows: int, cols: int, dr: int, dc: int) -> list[tuple[np.ndarray, np.ndarray]]:
    """Pairs of points (r, c) and (r + dr, c + dc), in groups in which no point comes twice."""
    r, c = np.meshgrid(np.arange(max(0, -dr), rows - max(0, dr)), np.arange(max(0, -dc), cols - max(0, dc)), indexing="ij")
    a, b = (r * cols + c).ravel(), ((r + dr) * cols + c + dc).ravel()
    step = (r // max(abs(dr), 1) if dr else c // max(abs(dc), 1)).ravel() % 2
    return [(a[step == s], b[step == s]) for s in (0, 1)]


def hold(p: np.ndarray, pairs: list, lengths: list[np.ndarray], stiff: float, only_pull: bool = False) -> None:
    for (a, b), length in zip(pairs, lengths, strict=True):
        d = p[b] - p[a]
        now = np.linalg.norm(d, axis=1, keepdims=True)
        gap = now - length[:, None]
        if only_pull:
            gap = np.maximum(gap, 0)
        move = 0.5 * stiff * gap * d / np.maximum(now, 1e-9)
        p[a] += move
        p[b] -= move


def out_of_the_mattress(p: np.ndarray, before: np.ndarray, half: float, length: float, grip: float) -> None:
    """Points inside the rounded mattress go to its surface and stick there a little."""
    # the mattress fills |x| <= half, z <= length and y <= 0; only its upper edges are round
    q = np.stack([np.abs(p[:, 0]) - (half - ROUND), p[:, 1] + ROUND, p[:, 2] - (length - ROUND)], axis=1)
    outside = np.maximum(q, 0)
    far = np.linalg.norm(outside, axis=1)
    deep = np.where(far > 0, far - ROUND, q.max(axis=1) - ROUND)
    hit = deep < 0
    if not hit.any():
        return
    n = np.zeros_like(p)
    some = far > 1e-9
    n[some] = outside[some] / far[some, None]
    n[~some, 1] = 1.0
    n[:, 0] *= np.sign(p[:, 0])
    p[hit] -= deep[hit, None] * n[hit]
    slid = p[hit] - before[hit]
    along = slid - (slid * n[hit]).sum(axis=1, keepdims=True) * n[hit]
    p[hit] -= grip * along


def drape(width: float, rng: np.random.Generator, *, rows: int = 44, cols: int = 52, steps: int = 420) -> tuple[np.ndarray, np.ndarray]:
    """The cloth on a mattress of this width: (points as rows x cols x 3, their place on the flat cloth in metres)."""
    half = width / 2
    across, along = width + 2 * DROP, COVERS + DROP
    s, t = np.linspace(-across / 2, across / 2, cols), np.linspace(0, along, rows)
    flat = np.stack(np.meshgrid(t, s, indexing="ij"), axis=-1)[..., ::-1]  # (rows, cols, (across, along))
    # cloth that is a little too large in patches: it cannot lie flat and makes soft creases
    waves = sum(rng.normal() * np.cos(rng.uniform(-9, 9) * flat[..., 0] + rng.uniform(-9, 9) * flat[..., 1] + rng.uniform(0, 6.3)) for _ in range(16)) / 4
    on_top = np.clip((half - 0.05 - np.abs(flat[..., 0])) / 0.1, 0, 1) * np.clip((COVERS - 0.05 - flat[..., 1]) / 0.1, 0, 1)
    loose = 1.0 + on_top * (0.022 + 0.022 * np.clip(waves, -1, 1))
    p = np.zeros((rows, cols, 3))
    p[..., 0], p[..., 2] = flat[..., 0], flat[..., 1]
    p[..., 1] = 0.05 + 0.03 * waves + rng.normal(0, 0.002, (rows, cols))
    p = p.reshape(-1, 3)
    kinds = [((0, 1), 1.0), ((1, 0), 1.0), ((1, 1), 0.35), ((1, -1), 0.35), ((0, 2), 0.07), ((2, 0), 0.07)]
    held = []
    size = loose.ravel()
    for (dr, dc), stiff in kinds:
        pairs = springs(rows, cols, dr, dc)
        rest = np.hypot(dr * along / (rows - 1), dc * across / (cols - 1))
        held.append((pairs, [rest * (size[a] + size[b]) / 2 for a, b in pairs], stiff))
    before = p.copy()
    dt = 1 / 90
    for step in range(steps):
        speed = (p - before) * (0.985 if step < steps * 0.6 else 0.9)
        before = p.copy()
        p = p + speed
        p[:, 1] -= 5.5 * dt * dt  # slow motion: with full weight the cloth would stretch between two rounds of `hold`
        for _ in range(12):
            for pairs, rest, stiff in held:
                hold(p, pairs, rest, stiff)
            out_of_the_mattress(p, before, half, COVERS, 0.6)
    return p.reshape(rows, cols, 3), flat


def normals_of(p: np.ndarray, faces: np.ndarray) -> np.ndarray:
    n = np.zeros_like(p)
    f = np.cross(p[faces[:, 1]] - p[faces[:, 0]], p[faces[:, 2]] - p[faces[:, 0]])
    for k in range(3):
        np.add.at(n, faces[:, k], f)
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)


def in_the_folds(p: np.ndarray, normals: np.ndarray, faces: np.ndarray, reach: int = 5) -> np.ndarray:
    """How light each point is, 0.72 to 1.06: a crease lies in its own shadow. The app's light comes from all sides and would
    show none of them."""
    a, b = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]).T
    count = np.bincount(a, minlength=len(p)) + np.bincount(b, minlength=len(p))
    around = p.copy()
    for _ in range(reach):
        total = np.stack([np.bincount(a, around[b, k], len(p)) + np.bincount(b, around[a, k], len(p)) for k in range(3)], axis=1)
        around = 0.4 * around + 0.6 * total / np.maximum(count, 1)[:, None]
    deep = ((around - p) * normals).sum(axis=1)
    return np.clip(1.0 - 26 * deep, 0.72, 1.06)


def grid_faces(rows: int, cols: int, start: int = 0) -> np.ndarray:
    r, c = np.meshgrid(np.arange(rows - 1), np.arange(cols - 1), indexing="ij")
    a = (r * cols + c).ravel() + start
    return np.concatenate([np.stack([a, a + cols, a + cols + 1], axis=1), np.stack([a, a + cols + 1, a + 1], axis=1)])


def smoothed(p: np.ndarray, times: int) -> np.ndarray:
    for _ in range(times):
        q = np.pad(p, ((1, 1), (1, 1), (0, 0)), mode="reflect", reflect_type="odd")
        p = 0.5 * p + 0.125 * (q[:-2, 1:-1] + q[2:, 1:-1] + q[1:-1, :-2] + q[1:-1, 2:])
    return p


def duvet(width: float, rng: np.random.Generator) -> dict[str, np.ndarray]:
    cloth, flat = drape(width, rng)
    rows, cols = cloth.shape[:2]
    cloth = smoothed(cloth, 1)
    faces = grid_faces(rows, cols)
    up = normals_of(cloth.reshape(-1, 3), faces).reshape(rows, cols, 3)
    up = smoothed(up, 3)
    up /= np.linalg.norm(up, axis=-1, keepdims=True)
    across, along, half = width + 2 * DROP, COVERS + DROP, width / 2
    # the filling: thinner towards the hem, which is round; thicker in soft patches; double where it is folded back
    edge = np.minimum.reduce([flat[..., 0] + across / 2, across / 2 - flat[..., 0], flat[..., 1], along - flat[..., 1]])
    hem = np.sqrt(np.clip(1 - (1 - np.clip(edge / 0.055, 0, 1)) ** 2, 0, 1))
    # filling never lies even: soft hills, and creases that run mostly from side to side where people pull it straight
    hills = sum(rng.normal() * np.cos(rng.uniform(-11, 11) * flat[..., 0] + rng.uniform(-11, 11) * flat[..., 1] + rng.uniform(0, 6.3)) for _ in range(12)) / 3.5
    bend = sum(rng.normal(0, 0.05) * np.cos(rng.uniform(1, 5) * flat[..., 0] + rng.uniform(0, 6.3)) for _ in range(4))
    creases = sum(rng.uniform(0.4, 1) * np.exp(-(((flat[..., 1] - at - bend - slant * flat[..., 0]) / 0.05) ** 2))
                  * np.exp(-(((flat[..., 0] - mid) / long) ** 2))
                  for at, slant, mid, long in zip(rng.uniform(0.4, along - 0.1, 13), rng.normal(0, 0.25, 13), rng.uniform(-half, half, 13),
                                                  rng.uniform(0.2, 0.5, 13), strict=True))  # fmt: skip
    fold = 0.30
    back = np.clip((fold + 0.02 - flat[..., 1]) / 0.03, 0, 1)
    back = back * back * (3 - 2 * back)
    thick = FILLING * hem * (1 + 0.4 * np.clip(hills, -1, 1) - 0.62 * np.clip(creases, 0, 1.1)) + 0.021 * back * hem
    top = cloth + up * thick[..., None]
    under = cloth + up * 0.001
    points, uv = [top.reshape(-1, 3)], [flat.reshape(-1, 2)]
    parts = [faces]
    # the inside of the hem, seen at the hanging edges from below: a strip of the cloth itself, two rows wide
    ring = [np.concatenate([np.arange(cols), (np.arange(1, rows) * cols + cols - 1), ((rows - 1) * cols + np.arange(cols - 2, -1, -1)),
                            np.arange(rows - 2, 0, -1) * cols])]  # fmt: skip
    inner_r = np.clip(np.arange(rows), 2, rows - 3)
    inner_c = np.clip(np.arange(cols), 2, cols - 3)
    inner = (inner_r[:, None] * cols + inner_c[None, :]).ravel()[ring[0]]
    n = len(ring[0])
    start = rows * cols
    points += [under.reshape(-1, 3)[ring[0]], under.reshape(-1, 3)[inner]]
    uv += [flat.reshape(-1, 2)[ring[0]], flat.reshape(-1, 2)[inner]]
    i, j = np.arange(n), (np.arange(n) + 1) % n
    outer, a, b = ring[0], start + i, start + n + i
    parts.append(np.concatenate([np.stack([outer[i], start + j, a], 1), np.stack([outer[i], outer[j], start + j], 1),
                                 np.stack([a, start + j, start + n + j], 1), np.stack([a, start + n + j, b], 1)]))  # fmt: skip
    p, f = np.concatenate(points), np.concatenate(parts)
    folded = int(np.searchsorted(flat[:, 0, 1], fold))  # whole rows, or its edge would be a saw
    cuff = (f.min(axis=1) // cols < folded) & (np.arange(len(f)) < len(faces))
    light = in_the_folds(p[: rows * cols], normals_of(p[: rows * cols], faces), faces)
    light = np.concatenate([light, np.full(2 * n, 0.8)])
    return {"points": p, "uv": np.concatenate(uv), "faces": f, "cuff": cuff, "light": light}


def pillow(rng: np.random.Generator, *, w: float = 0.72, h: float = 0.48, cols: int = 21, rows: int = 15, steps: int = 360) -> dict[str, np.ndarray]:
    """Lying in the x-y plane with its middle at 0, its thickness along z."""
    s, t = np.linspace(-w / 2, w / 2, cols), np.linspace(-h / 2, h / 2, rows)
    flat = np.stack(np.meshgrid(t, s, indexing="ij"), axis=-1)[..., ::-1]
    edge = np.zeros((rows, cols), dtype=bool)
    edge[[0, -1]] = edge[:, [0, -1]] = True
    front = np.arange(rows * cols).reshape(rows, cols)
    back = front.copy()
    back[~edge] = rows * cols + np.arange((~edge).sum())
    count = rows * cols + int((~edge).sum())
    p = np.zeros((count, 3))
    p[front.ravel(), :2] = p[back.ravel(), :2] = flat.reshape(-1, 2)
    p[front[~edge], 2], p[back[~edge], 2] = 0.01, -0.01
    p[:, 2] += rng.normal(0, 0.0015, count)
    ff, fb = grid_faces(rows, cols), grid_faces(rows, cols)[:, ::-1]
    faces = np.concatenate([front.ravel()[ff], back.ravel()[fb]])
    faces = faces[:, ::-1] if _volume(p, faces) < 0 else faces
    loose = 1 + 0.012 * rng.normal(size=count).clip(-1.5, 1.5)
    held = []
    for (dr, dc), stiff in [((0, 1), 1.0), ((1, 0), 1.0), ((1, 1), 0.5), ((1, -1), 0.5), ((0, 2), 0.12), ((2, 0), 0.12)]:
        rest = np.hypot(dr * h / (rows - 1), dc * w / (cols - 1))
        for sheet in (front.ravel(), back.ravel()):
            pairs = [(sheet[a], sheet[b]) for a, b in springs(rows, cols, dr, dc)]
            held.append((pairs, [rest * (loose[a] + loose[b]) / 2 for a, b in pairs], stiff))
    before, full = p.copy(), 0.40 * w * h * 0.185
    for step in range(steps):
        speed = (p - before) * 0.93
        before = p.copy()
        p = p + speed
        push = min(1.0, step / 60) * max(0.0, 1.35 - _volume(p, faces) / full)
        p += normals_of(p, faces) * push * 0.0026
        p[:, 1] -= 0.00006  # its filling sinks a little
        for _ in range(8):
            for pairs, rest, stiff in held:
                hold(p, pairs, rest, stiff, only_pull=stiff == 1.0 and step < steps // 2)
    p -= (p.max(axis=0) + p.min(axis=0)) / 2
    light = in_the_folds(p, normals_of(p, faces), faces, reach=3)
    uv = np.zeros((count, 2))
    uv[back.ravel()] = flat.reshape(-1, 2) + [3, 0]
    uv[front.ravel()] = flat.reshape(-1, 2)
    return {"points": p, "uv": uv, "faces": faces, "light": np.clip(light, 0.8, 1.04)}


def _volume(p: np.ndarray, faces: np.ndarray) -> float:
    a, b, c = (p[faces[:, i]] for i in range(3))
    return float((np.cross(a, b) * c).sum() / 6)


def mattress(*, n: int = 13) -> dict[str, np.ndarray]:
    """A block of 1 x 1 x 1 on y = 0 with corners that are made round when it gets its real size: `round` says how far each
    point sits from the middle of its corner. A seam runs around its upper and its lower edge."""
    quarter = np.linspace(0, np.pi / 2, 4)
    ring_xy = []  # the outline from above: a rounded rectangle as (corner, direction)
    for corner, start in (((1, 1), 0), ((-1, 1), np.pi / 2), ((-1, -1), np.pi), ((1, -1), 1.5 * np.pi)):
        ring_xy += [(corner, (np.cos(start + q), np.sin(start + q))) for q in quarter]
    corner = np.array([c for c, _ in ring_xy], dtype=float)
    way = np.array([d for _, d in ring_xy])
    levels = []  # (height 0..1, inset of the outline in radii, lift in radii)
    for q in np.linspace(0, np.pi / 2, 5):
        levels.append((0.0, 1 - np.sin(q), 1 - np.cos(q)))
    for q in np.linspace(np.pi / 2, 0, 5):
        levels.append((1.0, 1 - np.sin(q), -(1 - np.cos(q))))
    m = len(corner)
    base, rounding, faces = [], [], []
    for height, inset, lift in levels:
        base.append(np.column_stack([corner[:, 0] / 2, np.full(m, height), corner[:, 1] / 2]))
        rounding.append(np.column_stack([-corner[:, 0] + way[:, 0] * (1 - inset), np.full(m, lift), -corner[:, 1] + way[:, 1] * (1 - inset)]))
    for k in range(len(levels) - 1):
        i, j = np.arange(m), (np.arange(m) + 1) % m
        a, b = k * m, (k + 1) * m
        faces += [np.stack([a + i, b + i, b + j], 1), np.stack([a + i, b + j, a + j], 1)]
    for ring, flip in ((0, False), (len(levels) - 1, True)):  # its bottom and its top
        i = np.arange(1, m - 1)
        fan = np.stack([np.zeros_like(i), i, i + 1], 1) + ring * m
        faces.append(fan[:, ::-1] if flip else fan)
    return {"points": np.concatenate(base), "round": np.concatenate(rounding), "faces": np.concatenate(faces)}


def fabric(source: Path, target: Path) -> None:
    """The weave without its colour: light and nearly white, so that a colour laid over it stays that colour."""
    from PIL import Image

    grey = np.asarray(Image.open(source).convert("L").resize((512, 512), Image.Resampling.LANCZOS), dtype=float)
    grey = (grey - grey.mean()) / grey.std()
    light = np.clip(232 + 9 * grey, 190, 255).astype(np.uint8)
    Image.fromarray(light).convert("RGB").save(target, "WEBP", quality=82, method=6)


def main() -> None:
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("--linen", type=Path, help="rough_linen_diff_1k.jpg from polyhaven.com (CC0), to make linen.webp again")
    ask.add_argument("--only", choices=WIDTHS, help="one width, to try something")
    ask.add_argument("--out", type=Path, default=OUT)
    args = ask.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    kit: dict[str, np.ndarray] = {}
    names = [args.only] if args.only else list(WIDTHS)
    with ProcessPoolExecutor(max_workers=2) as pool:
        duvets = list(pool.map(duvet, [WIDTHS[n] for n in names], [np.random.default_rng(40 + list(WIDTHS).index(n)) for n in names]))
    for name, made in zip(names, duvets, strict=True):
        print(f"{name}: {len(made['faces']):,} triangles, y {made['points'][:, 1].min():.3f} to {made['points'][:, 1].max():.3f}")
        kit |= {f"{name}.{k}": v for k, v in made.items()}
    for n in range(2):
        made = pillow(np.random.default_rng(7 + n))
        print(f"pillow {n}: {len(made['faces']):,} triangles, {np.ptp(made['points'], axis=0).round(3)}")
        kit |= {f"pillow{n}.{k}": v for k, v in made.items()}
    kit |= {f"mattress.{k}": v for k, v in mattress().items()}
    small = {k: v.astype(np.float32) if v.dtype.kind == "f" else v.astype(np.uint16) if v.dtype.kind == "i" else v for k, v in kit.items()}
    np.savez_compressed(args.out / "kit.npz", **small, widths=np.array(list(WIDTHS.values()), dtype=np.float32))
    print(f"{(args.out / 'kit.npz').stat().st_size // 1024} KB")
    if args.linen:
        fabric(args.linen, args.out / "linen.webp")


if __name__ == "__main__":
    main()
