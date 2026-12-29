"""Cutting the model of a whole set into its pieces with upright cuts.

The model is looked at standing on the floor with its front to +Z (its fitted file, with its own proportions back). Cuts
across the width (x) and across the depth (z) are given as shares of the model, 0..1 from the left and from the back.
They make a grid; every cell belongs to one piece, or to none.

  * A bit that only leans over a cut is not cut there: no slivers.
  * A loose bit (a handle, a leg that touches nothing) goes to the piece it stands in, else to the one whose middle is
    nearest.
  * Where a cut goes through solid material, both sides are closed in the colour of the material next to it.

Pictures are copied as they are, never decoded: a 4096 px texture costs no memory here.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from naqshkaar_dashboard import mesh, parts

LEAN = 0.03  # a bit that reaches this little over a cut (of its own width) is not cut there: no slivers
LOOSE = 0.02  # a bit with less of the surface than this is loose
LEAST = 0.004  # a cell with less of the surface holds nothing
GAP = 0.0015  # a slice with less of the surface than this is a gap


@dataclass
class Bag:
    """Triangles of one material: corners with place, direction and texture position."""

    material: int | None
    points: np.ndarray  # (n, 3)
    normals: np.ndarray
    uv: np.ndarray
    faces: np.ndarray  # (m, 3)

    def take(self, wanted: np.ndarray) -> Bag:
        faces = self.faces[wanted]
        used, back = np.unique(faces, return_inverse=True)
        return Bag(self.material, self.points[used], self.normals[used], self.uv[used], back.reshape(-1, 3))


def _local(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.asarray(node["matrix"], dtype=float).reshape(4, 4).T
    out = np.eye(4)
    x, y, z, w = node.get("rotation", (0.0, 0.0, 0.0, 1.0))
    out[:3, :3] = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]) * np.asarray(node.get("scale", (1.0, 1.0, 1.0)))  # fmt: skip
    out[:3, 3] = node.get("translation", (0.0, 0.0, 0.0))
    return out


def _floats(gltf: dict, binary: bytes, index: int) -> np.ndarray:
    values = mesh.read_accessor(gltf, binary, index)
    if gltf["accessors"][index].get("normalized"):
        return values.astype(float) / np.iinfo(values.dtype).max
    return values.astype(float)


def read(gltf: dict, binary: bytes) -> list[Bag]:
    """Every triangle of the scene where it stands, by material."""
    nodes = gltf.get("nodes", [])
    scenes = gltf.get("scenes") or [{"nodes": list(range(len(nodes)))}]
    todo = [(i, np.eye(4)) for i in scenes[gltf.get("scene", 0)].get("nodes", [])]
    out: list[Bag] = []
    while todo:
        index, above = todo.pop()
        node = nodes[index]
        here = above @ _local(node)
        todo += [(c, here) for c in node.get("children", [])]
        if "mesh" not in node:
            continue
        for primitive in gltf["meshes"][node["mesh"]]["primitives"]:
            if primitive.get("mode", 4) != 4:
                continue
            about = primitive["attributes"]
            points = _floats(gltf, binary, about["POSITION"]) @ here[:3, :3].T + here[:3, 3]
            faces = (mesh.read_accessor(gltf, binary, primitive["indices"]).astype(np.int64).reshape(-1, 3)
                     if "indices" in primitive else np.arange(len(points)).reshape(-1, 3))  # fmt: skip
            if np.linalg.det(here[:3, :3]) < 0:
                faces = faces[:, ::-1]
            if "NORMAL" in about:
                normals = _floats(gltf, binary, about["NORMAL"]) @ np.linalg.inv(here[:3, :3])
            else:
                flat = np.cross(points[faces[:, 1]] - points[faces[:, 0]], points[faces[:, 2]] - points[faces[:, 0]])
                normals = np.zeros_like(points)
                for corner in range(3):
                    np.add.at(normals, faces[:, corner], flat)
            normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
            uv = (_floats(gltf, binary, about["TEXCOORD_0"]) if "TEXCOORD_0" in about
                  else np.zeros((len(points), 2)))  # fmt: skip
            out.append(Bag(primitive.get("material"), points, normals, uv, faces))
    return out


def write(gltf: dict, binary: bytes, bags: list[Bag]) -> bytes:
    """A file with only these triangles, and the materials and pictures they need."""
    out: dict = {"asset": {"version": "2.0", "generator": "naqshkaar split"}, "scene": 0, "scenes": [{"nodes": [0]}],
                 "nodes": [{"name": "piece", "mesh": 0}], "meshes": [{"primitives": []}], "accessors": [], "bufferViews": [],
                 "buffers": [{"byteLength": 0}]}  # fmt: skip
    chunks: list[bytes] = []
    length = 0

    def view(data: bytes, **about: int) -> int:
        nonlocal length
        pad = -length % 4
        chunks.append(b"\x00" * pad + data)
        out["bufferViews"].append({"buffer": 0, "byteOffset": length + pad, "byteLength": len(data), **about})
        length += pad + len(data)
        return len(out["bufferViews"]) - 1

    def accessor(values: np.ndarray, kind: str, **about: list[float]) -> int:
        index = kind == "SCALAR"
        data = values.astype(np.uint32 if index else np.float32)
        out["accessors"].append({"bufferView": view(data.tobytes(), target=34963 if index else 34962), "count": len(data),
                                 "componentType": 5125 if index else 5126, "type": kind, **about})  # fmt: skip
        return len(out["accessors"]) - 1

    for name in ("extensionsUsed", "extensionsRequired", "samplers"):
        if name in gltf:
            out[name] = gltf[name]
    known: dict[tuple[str, int], int] = {}

    def copied(kind: str, index: int) -> int:
        if (kind, index) in known:
            return known[kind, index]
        item = mesh.copy_of(gltf[kind][index])
        if kind == "materials":
            _each_texture(item, lambda ref: ref.update(index=copied("textures", ref["index"])))
        elif kind == "textures":
            if "source" in item:
                item["source"] = copied("images", item["source"])
            for extra in (item.get("extensions") or {}).values():
                if "source" in extra:
                    extra["source"] = copied("images", extra["source"])
        elif kind == "images" and "bufferView" in item:
            item["bufferView"] = view(mesh.image_bytes(gltf, binary, index))
        out.setdefault(kind, []).append(item)
        known[kind, index] = len(out[kind]) - 1
        return known[kind, index]

    for bag in bags:
        if not len(bag.faces):
            continue
        points = bag.points.astype(np.float32)
        primitive = {
            "attributes": {
                "POSITION": accessor(points, "VEC3", min=points.min(axis=0).tolist(), max=points.max(axis=0).tolist()),
                "NORMAL": accessor(bag.normals, "VEC3"), "TEXCOORD_0": accessor(bag.uv, "VEC2"),
            },
            "indices": accessor(bag.faces.reshape(-1), "SCALAR"),
        }  # fmt: skip
        if bag.material is not None:
            primitive["material"] = copied("materials", bag.material)
        out["meshes"][0]["primitives"].append(primitive)
    out["buffers"][0]["byteLength"] = length
    return mesh.write_glb(out, b"".join(chunks))


def _each_texture(material: dict, change) -> None:
    for value in material.values():
        if isinstance(value, dict):
            if "index" in value and isinstance(value["index"], int):
                change(value)
            else:
                _each_texture(value, change)


# ------------------------------------------------------------------------------ cutting


def _areas(bag: Bag) -> np.ndarray:
    a, b, c = (bag.points[bag.faces[:, i]] for i in range(3))
    return np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2


def _clip(bag: Bag, axis: int, at: float) -> tuple[Bag, Bag, np.ndarray, np.ndarray]:
    """(below, above, cut lines as pairs of points, their texture positions). New corners lie exactly on the cut."""
    side = bag.points[:, axis] - at
    high = side[bag.faces] > 0
    above, below = high.all(axis=1), ~high.any(axis=1)
    crossing = np.flatnonzero(~above & ~below)
    if not len(crossing):
        return bag.take(below), bag.take(above), np.zeros((0, 2, 3)), np.zeros((0, 2, 2))
    faces, up = bag.faces[crossing], high[crossing]
    # turn every triangle so that its lonely corner (the only one on its side) comes first
    lonely_up = up.sum(axis=1) == 1
    first = np.argmax(np.where(lonely_up[:, None], up, ~up), axis=1)
    turned = np.stack([np.take_along_axis(faces, ((first + k) % 3)[:, None], axis=1)[:, 0] for k in range(3)], axis=1)
    count = len(bag.points)

    def between(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        # always from the same end, also for the neighbour that knows this edge the other way round: the same numbers
        step = bag.points[a] - bag.points[b]
        lead = np.where(step[:, 0] != 0, step[:, 0], np.where(step[:, 1] != 0, step[:, 1], step[:, 2])) > 0
        a, b = np.where(lead, b, a), np.where(lead, a, b)
        share = (side[a] / (side[a] - side[b]))[:, None]
        points = bag.points[a] + share * (bag.points[b] - bag.points[a])
        points[:, axis] = at
        return points, bag.normals[a] + share * (bag.normals[b] - bag.normals[a]), bag.uv[a] + share * (bag.uv[b] - bag.uv[a])

    p, q = between(turned[:, 0], turned[:, 1]), between(turned[:, 0], turned[:, 2])
    n = len(crossing)
    more = Bag(bag.material, np.concatenate([bag.points, p[0], q[0]]), np.concatenate([bag.normals, p[1], q[1]]),
               np.concatenate([bag.uv, p[2], q[2]]), bag.faces)  # fmt: skip
    p_at, q_at = np.arange(count, count + n), np.arange(count + n, count + 2 * n)
    tip = np.stack([turned[:, 0], p_at, q_at], axis=1)
    rest = np.concatenate([np.stack([p_at, turned[:, 1], turned[:, 2]], axis=1), np.stack([p_at, turned[:, 2], q_at], axis=1)])
    twice = np.concatenate([lonely_up, lonely_up])
    upper = np.concatenate([bag.faces[above], tip[lonely_up], rest[~twice]])
    lower = np.concatenate([bag.faces[below], tip[~lonely_up], rest[twice]])

    def made(faces_: np.ndarray) -> Bag:
        a, b, c = (more.points[faces_[:, i]] for i in range(3))  # a corner exactly on the cut leaves triangles without area
        real = (a != b).any(axis=1) & (b != c).any(axis=1) & (a != c).any(axis=1)
        return Bag(more.material, more.points, more.normals, more.uv, faces_).take(real)

    return made(lower), made(upper), np.stack([p[0], q[0]], axis=1), np.stack([p[2], q[2]], axis=1)


def _inside(lines: np.ndarray, where: np.ndarray) -> np.ndarray:
    """Which points lie inside the closed lines (n, 2, 2)? Asked along both directions: a line that is not quite closed
    must not fill the outside."""
    def odd(a: np.ndarray, b: np.ndarray, p: np.ndarray) -> np.ndarray:
        out = np.zeros(len(p), dtype=bool)
        for start in range(0, len(p), 512):
            q = p[start : start + 512, None]
            spans = (a[:, 1] > q[..., 1]) != (b[:, 1] > q[..., 1])
            with np.errstate(divide="ignore", invalid="ignore"):
                x = a[:, 0] + (q[..., 1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
            out[start : start + 512] = (spans & (q[..., 0] < x)).sum(axis=1) % 2 == 1
        return out

    a, b = lines[:, 0], lines[:, 1]
    return odd(a, b, where) & odd(a[:, ::-1], b[:, ::-1], where[:, ::-1])


def _lid(material: int | None, lines: np.ndarray, uv: np.ndarray, axis: int, at: float, up: bool) -> Bag | None:
    """Closes a cut through solid material. One colour all over: that of the middle point of the cut, because between two
    points of a texture lies anything."""
    from scipy.spatial import Delaunay, QhullError

    if len(lines) < 3:
        return None
    flat_axes = [i for i in range(3) if i != axis]
    flat = lines[:, :, flat_axes].astype(np.float32).astype(float)  # as they are written: the lid shares the cut's corners
    corners = np.unique(flat.reshape(-1, 2), axis=0)
    if len(corners) < 3:
        return None
    try:
        faces = Delaunay(corners).simplices
    except QhullError:
        return None  # all of them on one line
    middle = corners[faces].mean(axis=1)
    faces = faces[_inside(flat, middle)]
    if not len(faces):
        return None
    points = np.zeros((len(corners), 3))
    points[:, flat_axes], points[:, axis] = corners, at
    direction = np.zeros(3)
    direction[axis] = -1.0 if up else 1.0  # the lid of the upper part looks down the axis
    out = np.cross(points[faces[:, 1]] - points[faces[:, 0]], points[faces[:, 2]] - points[faces[:, 0]])
    wrong = out @ direction < 0
    faces[wrong] = faces[wrong][:, ::-1]
    colour = uv.reshape(-1, 2)[len(uv)]
    return Bag(material, points, np.tile(direction, (len(points), 1)), np.tile(colour, (len(points), 1)), faces)


def _pieces_of(bags: list[Bag]) -> list[list[Bag]]:
    """Connected bits of the whole model: corners in the same place belong together, whatever their material."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    points = np.concatenate([b.points for b in bags])
    size = max(np.ptp(points, axis=0).max(), 1e-9)
    _, same = np.unique(np.round(points / size, 5), axis=0, return_inverse=True)
    same = same.reshape(-1)
    starts = np.cumsum([0, *(len(b.points) for b in bags)])
    faces = np.concatenate([same[b.faces + s] for b, s in zip(bags, starts[:-1], strict=True)])
    n = int(same.max()) + 1
    rows, cols = np.concatenate([faces[:, 0], faces[:, 1]]), np.concatenate([faces[:, 1], faces[:, 2]])
    count, label = connected_components(coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(n, n)), directed=False)
    of_face = label[faces[:, 0]]
    if count == 1:
        return [bags]
    out: dict[int, list[Bag]] = {}
    ends = np.cumsum([0, *(len(b.faces) for b in bags)])
    for bag, start, end in zip(bags, ends[:-1], ends[1:], strict=True):
        mine = of_face[start:end]
        order = np.argsort(mine, kind="stable")
        cuts = np.flatnonzero(np.diff(mine[order])) + 1
        for group in np.split(order, cuts):
            if len(group):
                out.setdefault(int(mine[group[0]]), []).append(bag.take(group))
    return list(out.values())


def bounds(bags: list[Bag]) -> tuple[np.ndarray, np.ndarray]:
    points = [b.points[np.unique(b.faces)] for b in bags if len(b.faces)]
    return np.min([p.min(axis=0) for p in points], axis=0), np.max([p.max(axis=0) for p in points], axis=0)


def _cell(value: np.ndarray, cuts: list[float]) -> np.ndarray:
    return np.searchsorted(np.asarray(cuts, dtype=float), value, side="left")


def check_cuts(cuts: list[float]) -> list[float]:
    """In order, inside the model, and not two in the same place."""
    out = sorted(float(c) for c in cuts)
    if len(out) > 6 or any(not 0.005 < c < 0.995 for c in out) or any(b - a < 0.01 for a, b in zip(out, out[1:], strict=False)):
        raise ValueError("The cuts must lie inside the model, apart from each other, at most six in each direction")
    return out


def cut(gltf: dict, binary: bytes, x: list[float], z: list[float], names: list[list[str | None]]) -> dict[str, bytes]:
    """{piece: its own file}. `names[row][column]` says which piece a cell belongs to: rows from the back, columns from
    the left. One name in cells that do not touch each other ("two side tables") means equal pieces: the fuller one is
    taken."""
    x, z = check_cuts(x), check_cuts(z)
    if len(names) != len(z) + 1 or any(len(row) != len(x) + 1 for row in names):
        raise ValueError("Every part between the cuts needs a name, or none")
    bags = read(gltf, binary)
    if not bags:
        raise ValueError("The file has no triangles")
    lo, hi = bounds(bags)
    at_x, at_z = [lo[0] + c * (hi[0] - lo[0]) for c in x], [lo[2] + c * (hi[2] - lo[2]) for c in z]
    total = sum(_areas(b).sum() for b in bags)

    wanted = _groups(names)  # cell -> (name, which of its separate places)
    inside: dict[tuple[str, int], list[Bag]] = {}
    loose: list[tuple[list[Bag], np.ndarray, float]] = []
    for bit in _pieces_of(bags):
        areas = [_areas(b) for b in bit]
        area = sum(a.sum() for a in areas)
        middles = np.concatenate([b.points[b.faces].mean(axis=1) for b in bit])
        weight = np.concatenate(areas)
        centre = (middles * weight[:, None]).sum(axis=0) / max(weight.sum(), 1e-12)
        if area < LOOSE * total:
            loose.append((bit, centre, area))
            continue
        for (r, c), piece in _slice(bit, at_x, at_z, wanted).items():
            if (r, c) in wanted:
                inside.setdefault(wanted[r, c], []).extend(piece)

    boxes = {k: bounds(v) for k, v in inside.items() if any(len(b.faces) for b in v)}
    if not boxes:
        raise ValueError("There is nothing between these cuts")
    for bit, centre, _ in loose:
        around = [k for k, (low, high) in boxes.items() if (centre >= low).all() and (centre <= high).all()]
        # inside one piece's own space: it is a bit of that piece, however far its middle is
        nearest = around[0] if len(around) == 1 else min(boxes, key=lambda k: float(np.linalg.norm(sum(boxes[k]) / 2 - centre)))
        named = wanted.get((int(_cell(centre[2:3], at_z)[0]), int(_cell(centre[:1], at_x)[0])))
        if named is None:
            continue  # it stands in a part that nobody wants
        inside[nearest].extend(bit)

    best: dict[str, tuple[float, list[Bag]]] = {}
    for (name, _), found in inside.items():
        area = sum(_areas(b).sum() for b in found)
        if area >= LEAST * total and (name not in best or area > best[name][0]):
            best[name] = (area, found)
    missing = sorted({n for row in names for n in row if n} - set(best))
    if missing:
        raise ValueError(f"There is nothing where “{missing[0]}” should be: move the cuts")
    return {name: write(gltf, binary, _joined(found)) for name, (_, found) in best.items()}


def _groups(names: list[list[str | None]]) -> dict[tuple[int, int], tuple[str, int]]:
    """Cells of the same name that touch each other are one place."""
    out: dict[tuple[int, int], tuple[str, int]] = {}
    count: dict[str, int] = {}
    for r, row in enumerate(names):
        for c, name in enumerate(row):
            if not name or (r, c) in out:
                continue
            place, todo = (name, count.get(name, 0)), [(r, c)]
            count[name] = place[1] + 1
            while todo:
                cell = todo.pop()
                if cell in out or not (0 <= cell[0] < len(names) and 0 <= cell[1] < len(row)) or names[cell[0]][cell[1]] != name:
                    continue
                out[cell] = place
                todo += [(cell[0] + 1, cell[1]), (cell[0] - 1, cell[1]), (cell[0], cell[1] + 1), (cell[0], cell[1] - 1)]
    return out


def _slice(bags: list[Bag], at_x: list[float], at_z: list[float], wanted: dict) -> dict[tuple[int, int], list[Bag]]:
    """The bit by cell. Between two cells of the same piece it is not cut."""
    out: dict[tuple[int, int], list[Bag]] = {}
    first, last = _reach(bags, 0, at_x)
    strips = _strips(bags, 0, at_x[first:last], lambda k: all(
        wanted.get((r, first + k)) == wanted.get((r, first + k + 1)) for r in range(len(at_z) + 1)))  # fmt: skip
    for column, strip in enumerate(strips, first):
        if not strip:
            continue
        top, bottom = _reach(strip, 2, at_z)
        for row, piece in enumerate(_strips(strip, 2, at_z[top:bottom], lambda k, c=column, t=top: (
                wanted.get((t + k, c)) == wanted.get((t + k + 1, c)))), top):  # fmt: skip
            out[row, column] = piece
    return out


def _reach(bags: list[Bag], axis: int, cuts: list[float]) -> tuple[int, int]:
    """The first and the last cell these triangles really stand in."""
    lo, hi = bounds(bags)
    lean = LEAN * (hi[axis] - lo[axis])
    ends = _cell(np.array([lo[axis] + lean, hi[axis] - lean]), cuts)
    return int(ends[0]), int(ends[1])


def _strips(bags: list[Bag], axis: int, cuts: list[float], same_piece) -> list[list[Bag]]:
    out, rest = [], bags
    for k, at in enumerate(cuts):
        lower, upper = [], []
        lines, uvs, most = [], [], (0, None)
        for bag in rest:
            below, above, line, uv = _clip(bag, axis, at)
            lower.append(below)
            upper.append(above)
            if len(line):
                lines.append(line)
                uvs.append(uv)
                if len(line) > most[0]:
                    most = (len(line), bag.material)
        if lines and not same_piece(k):
            # the materials together make the closed line: a lid per material would have holes
            for side, up in ((lower, False), (upper, True)):
                lid = _lid(most[1], np.concatenate(lines), max(uvs, key=len), axis, at, up)
                if lid is not None:
                    side.append(lid)
        out.append([b for b in lower if len(b.faces)])
        rest = [b for b in upper if len(b.faces)]
    return [*out, rest]


def _joined(bags: list[Bag]) -> list[Bag]:
    """One bag per material: thousands of loose bits must not become thousands of draw calls."""
    out: dict[int | None, list[Bag]] = {}
    for bag in bags:
        if len(bag.faces):
            out.setdefault(bag.material, []).append(bag)
    joined = []
    for material, group in out.items():
        starts = np.cumsum([0, *(len(b.points) for b in group)])
        joined.append(Bag(material, np.concatenate([b.points for b in group]), np.concatenate([b.normals for b in group]),
                          np.concatenate([b.uv for b in group]),
                          np.concatenate([b.faces + s for b, s in zip(group, starts[:-1], strict=True)])))  # fmt: skip
    return joined


# ------------------------------------------------------------------------------ where to cut


@dataclass
class Suggestion:
    x: list[float]
    z: list[float]
    names: list[list[str | None]]
    how: str  # gaps | sizes | none


def gaps(shares: np.ndarray, *, bins: int = 200) -> list[tuple[float, float]]:
    """Empty slices across one direction, as (from, to). `shares`: 0..1 of points spread evenly over the surface."""
    count = np.histogram(shares, bins=bins, range=(0.0, 1.0))[0] / max(len(shares), 1)
    out, start = [], None
    for i, empty in enumerate([*(count < GAP / 4), False]):
        if empty and start is None:
            start = i
        elif not empty and start is not None:
            if start > 0 and i < bins:
                out.append((start / bins, i / bins))
            start = None
    return out


def suggest(points: np.ndarray, components: list[dict]) -> Suggestion:
    """Cuts at the gaps that are really there, else where the listed sizes say that one piece ends. `points` lie evenly
    on the model (y up, front to +Z)."""
    lo, hi = points.min(axis=0), points.max(axis=0)
    share = (points - lo) / np.maximum(hi - lo, 1e-9)
    open_x, open_z = gaps(share[:, 0]), gaps(share[:, 2])
    boxes = _boxes(components)
    if boxes is None:
        x, z = [round((a + b) / 2, 4) for a, b in open_x[:4]], []
        return Suggestion(x, z, [[None] * (len(x) + 1)], "gaps" if x else "none")
    left, right, back, front = min(b[1] for b in boxes), max(b[2] for b in boxes), min(b[3] for b in boxes), max(b[4] for b in boxes)
    boxes = [(k, (a - left) / (right - left), (b - left) / (right - left), (c - back) / (front - back), (d - back) / (front - back))
             for k, a, b, c, d in boxes]  # fmt: skip
    x, moved_x = _cuts([(b[1], b[2]) for b in boxes], open_x)
    z, moved_z = _cuts([(b[3], b[4]) for b in boxes], open_z)
    names: list[list[str | None]] = []
    for r in range(len(z) + 1):
        row: list[str | None] = []
        for c in range(len(x) + 1):
            row.append(_name_of((*[0.0, *x, 1.0][c : c + 2], *[0.0, *z, 1.0][r : r + 2]), boxes))
        names.append(row)
    return Suggestion(x, z, names, "gaps" if moved_x or moved_z else "sizes")


def layout(components: list[dict]) -> tuple[float, float] | None:
    """How wide and how deep the whole set is when its pieces stand as the app places them, in metres."""
    boxes = _boxes(components)
    if boxes is None:
        return None
    return max(b[2] for b in boxes) - min(b[1] for b in boxes), max(b[4] for b in boxes) - min(b[3] for b in boxes)


def _boxes(components: list[dict]) -> list[tuple[str, float, float, float, float]] | None:
    """(piece, left, right, back, front) of every single piece, in metres; the back is the smaller number."""
    singles = parts.one_by_one(components)
    if singles is None or len(singles) < 2:
        return None
    keys, out = [k for k, _ in parts.keyed(components)], []
    for (n, piece), (x, y, turn) in zip(singles, parts.spots([p for _, p in singles]), strict=True):
        w, d = (piece[3], piece[2]) if turn % 180 else (piece[2], piece[3])
        out.append((keys[n], x - w / 2, x + w / 2, -y - d / 2, -y + d / 2))
    return out


def _name_of(cell: tuple[float, float, float, float], boxes: list[tuple[str, float, float, float, float]]) -> str:
    """The piece that lies in this cell with the largest part of itself; in an empty cell the nearest one."""

    def share(box: tuple[str, float, float, float, float]) -> float:
        across = max(0.0, min(cell[1], box[2]) - max(cell[0], box[1])) / max(box[2] - box[1], 1e-9)
        along = max(0.0, min(cell[3], box[4]) - max(cell[2], box[3])) / max(box[4] - box[3], 1e-9)
        return across * along

    def far(box: tuple[str, float, float, float, float]) -> float:
        x, z = (cell[0] + cell[1]) / 2, (cell[2] + cell[3]) / 2
        return max(box[1] - x, x - box[2], 0) + max(box[3] - z, z - box[4], 0)

    best = max(boxes, key=share)
    return best[0] if share(best) > 0.05 else min(boxes, key=far)[0]


def _cuts(spans: list[tuple[float, float]], found: list[tuple[float, float]]) -> tuple[list[float], bool]:
    """Between two pieces that do not overlap in this direction, moved into a gap that is near."""
    out, moved = [], False
    order = sorted(spans)
    reach = order[0][1]
    for start, end in order[1:]:
        if start >= reach - 1e-6:
            at = (start + reach) / 2
            near = min(found, key=lambda g: abs((g[0] + g[1]) / 2 - at), default=None)
            if near is not None and abs((near[0] + near[1]) / 2 - at) < 0.1:
                at, moved = (near[0] + near[1]) / 2, True
            out.append(round(at, 4))
        reach = max(reach, end)
    return out, moved


def picture(points: np.ndarray, normals: np.ndarray, colour: np.ndarray, *, from_above: bool, side: int = 480):
    """The model as a flat drawing without perspective: from the front, or from above with the back at the top. Exactly as
    wide as the model, so a share of the picture is the same share of the model."""
    from PIL import Image

    lo, hi = points.min(axis=0), points.max(axis=0)
    size = np.maximum(hi - lo, 1e-9)
    down, toward = (2, 1) if from_above else (1, 2)
    scale = side / max(size[0], size[down])
    width, height = max(8, round(size[0] * scale)), max(8, round(size[down] * scale))
    facing = normals[:, toward] > -0.05  # a surface has an inside too: it must not be seen between the dots of the outside
    points, normals, colour = points[facing], normals[facing], colour[facing]
    across = (points[:, 0] - lo[0]) / size[0] * (width - 1)
    along = (points[:, down] - lo[down]) / size[down] * (height - 1)
    if not from_above:
        along = height - 1 - along
    # neither may what lies behind something else
    depth = (points[:, toward] - lo[toward]) / size[toward]
    block = (along // 5).astype(int) * (width // 5 + 1) + (across // 5).astype(int)
    front = np.zeros(block.max() + 1)
    np.maximum.at(front, block, depth)
    seen_at_all = depth > front[block] - 0.018
    points, normals, colour, across, along = (v[seen_at_all] for v in (points, normals, colour, across, along))
    order = np.argsort(points[:, toward], kind="stable")
    light = 0.72 + 0.28 * np.clip(normals[order, toward], 0, 1)
    shades = np.clip(colour[order] * light[:, None], 0, 255).astype(np.uint8)
    out = np.full((height, width, 3), 255, dtype=np.uint8)
    # small dots close the holes between the points; the ones in front are drawn last
    x = (across[order].astype(int)[:, None] + [0, 1, 0, 1]).reshape(-1)
    y = (along[order].astype(int)[:, None] + [0, 0, 1, 1]).reshape(-1)
    seen = np.zeros((height, width), dtype=bool)
    where = np.clip(y, 0, height - 1), np.clip(x, 0, width - 1)
    out[where], seen[where] = np.repeat(shades, 4, axis=0), True
    holes = ndimage.binary_closing(np.pad(seen, 6), iterations=4)[6:-6, 6:-6] & ~seen
    if holes.any():
        near = ndimage.distance_transform_edt(~seen, return_distances=False, return_indices=True)
        out[holes] = out[tuple(near[:, holes])]
    return Image.fromarray(out)
