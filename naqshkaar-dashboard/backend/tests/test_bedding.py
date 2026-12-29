"""A made bed: the bedding lies on the mattress, stays inside the listed size and cuts through nothing."""

import os
from pathlib import Path

import numpy as np
import pytest
from scipy import ndimage

from naqshkaar_dashboard import bedding as b
from naqshkaar_dashboard import mesh
from naqshkaar_dashboard.services import dress
from test_split import glb

# Real models are the store's shapes and are not in the repository. On the owner's computer:
#   REAL_BEDS=<folder with the fitted files of beds> pytest tests/test_bedding.py
REAL = sorted(Path(os.environ["REAL_BEDS"]).glob("*.fit.glb")) if os.environ.get("REAL_BEDS") else []


def bed(width, *, length=2.0, rail=0.35, foot=0.35, head=1.1, side=0.05, top=0.55):
    """A bed as boxes: (parts beside the mattress as (lo, hi), points, normals, size, the mattress)."""
    full = (width + 2 * side, length + 0.12, max(head, foot, top))
    boxes = {
        "mattress": ((-width / 2, 0.2, -length / 2 + 0.02), (width / 2, top, length / 2 + 0.02)),
        "left": ((-full[0] / 2, 0.1, -length / 2), (-width / 2, rail, length / 2)),
        "right": ((width / 2, 0.1, -length / 2), (full[0] / 2, rail, length / 2)),
        "head": ((-full[0] / 2, 0, -full[1] / 2), (full[0] / 2, head, -length / 2 + 0.02)),
        "foot": ((-full[0] / 2, 0, length / 2 + 0.02), (full[0] / 2, foot, full[1] / 2)),
    }
    made = []
    for lo, hi in boxes.values():
        made.append((hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2], (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2, lo[1]))
    return boxes, made, full


def model(made) -> bytes:
    import io

    import trimesh

    scene = trimesh.Scene()
    for w, h, d, x, z, low in made:
        box = trimesh.creation.box(extents=(w, h, d))
        box.apply_translation((x, low + h / 2, z))
        scene.add_geometry(box)
    assert io
    return scene.export(file_type="glb")


def everything(parts):
    return np.concatenate([p.points for p in parts])


def lies_well(found, parts, m, size):
    """What must hold on every bed, whatever its shape."""
    points = found[0]
    every = everything(parts)
    assert (np.abs(every[:, 0]) <= size[0] / 2 + 1e-6).all() and (np.abs(every[:, 2]) <= size[1] / 2 + 1e-6).all()
    assert every[:, 1].min() >= 0 and every[:, 1].max() <= size[2] + 1e-6
    cover = np.concatenate([p.points for p in parts if p.name.startswith("bedding duvet")])
    head = cover[cover[:, 2] < cover[:, 2].min() + 0.03]  # its head end, across the whole mattress
    inner = head[(head[:, 0] > m.left + 0.08) & (head[:, 0] < m.right - 0.08)]
    assert abs(inner[:, 1].min() - m.top) <= 0.01  # it does not float
    for pillow in (p for p in parts if "pillow" in p.name):
        assert -0.02 <= pillow.points[:, 1].min() - m.top <= 0.01, pillow.name
    board = b.headboard(points, m)
    if board is not None:
        assert every[every[:, 1] > m.top + 0.05][:, 2].min() >= board - 0.005
    # what hangs down beside the mattress hangs in the open: nothing of the bed stands higher in that place
    # (the lowest of the cells around it: a footboard that starts in the same cell of 2 cm is beside it, not below it)
    field = ndimage.minimum_filter(np.nan_to_num(b.heights(points, found[1], size[:2]), nan=-1.0), size=3)
    aside = cover[(cover[:, 0] < m.left - 0.01) | (cover[:, 0] > m.right + 0.01) | (cover[:, 2] > m.front + 0.01)]
    if len(aside):
        c = np.clip(((aside[:, 0] + size[0] / 2) / b.CELL).astype(int), 0, field.shape[1] - 1)
        r = np.clip(((aside[:, 2] + size[1] / 2) / b.CELL).astype(int), 0, field.shape[0] - 1)
        above = field[r, c] - aside[:, 1]
        assert (above > 0.012).mean() < 0.06, f"{(above > 0.012).mean():.1%} of it runs into the frame"


@pytest.mark.parametrize("width", [0.9, 1.0, 1.07, 1.2, 1.37, 1.52, 1.6, 1.83, 1.93, 2.0])
@pytest.mark.parametrize(
    "frame", [{}, {"foot": 0.9}, {"rail": 0.56, "foot": 0.56}, {"side": 0.004, "rail": 0.3}, {"head": 0.55, "top": 0.42}, {"top": 0.8, "rail": 0.5}],
    ids=["low rails", "footboard", "rails as high as the mattress", "no room at the sides", "no headboard", "high"],
)  # fmt: skip
def test_the_bedding_lies_on_every_width_of_mattress(width, frame):
    boxes, made, size = bed(width, **frame)
    found = dress.shape(model(made))
    m = b.find(found[0], found[1], found[2][:2])
    lo, hi = boxes["mattress"]
    assert m.top == pytest.approx(frame.get("top", 0.55), abs=0.012)
    if frame.get("rail", 0.35) < frame.get("top", 0.55) - 0.05:  # else the rails belong to the flat area too
        assert (m.left, m.right) == pytest.approx((lo[0], hi[0]), abs=0.025)
    for pillows in (0, 2, 4):
        parts = b.dress(found[0], found[2], m, b.Look("sage", pillows))
        assert sum(p.name.startswith("bedding pillow") for p in parts) == pillows
        assert sum(len(p.faces) for p in parts) <= 10_000
        lies_well(found, parts, m, size)
        every = everything(parts)
        for name in ("left", "right", "head", "foot"):  # not one corner deep inside the wood
            low, high = np.array(boxes[name][0]) + 0.012, np.array(boxes[name][1]) - 0.012
            if (high > low).all():
                assert ((every > low) & (every < high)).all(axis=1).mean() < 0.002, name


def test_pillows_lean_on_the_headboard_and_do_not_run_into_each_other():
    _, made, _ = bed(1.83)
    found = dress.shape(model(made))
    m = b.find(found[0], found[1], found[2][:2])
    parts = {p.name: p.points for p in b.dress(found[0], found[2], m, b.Look("white", 4))}
    back, front = parts["bedding pillow 1"], parts["bedding pillow 3"]
    board = b.headboard(found[0], m)
    assert back[:, 2].min() == pytest.approx(board, abs=0.01) and front[:, 2].mean() > back[:, 2].mean() + 0.1
    assert abs(parts["bedding pillow 1"][:, 0].max() - m.left) < m.width / 2 + 0.03  # each on its own half


def test_a_frame_without_a_mattress_gets_one():
    _, made, size = bed(1.52, top=0.32)
    found = dress.shape(model(made))
    m = b.find(found[0], found[1], found[2][:2])
    parts = b.dress(found[0], found[2], m, b.Look("cream", 2, add_mattress=True))
    added = next(p for p in parts if p.name == "bedding mattress")
    assert added.points[:, 1].min() == pytest.approx(m.top) and np.ptp(added.points[:, 1]) == pytest.approx(b.ADDED_M, abs=1e-6)
    assert np.ptp(added.points[:, 0]) == pytest.approx(m.width, abs=0.01)
    outward = (added.normals * (added.points - added.points.mean(axis=0))).sum(axis=1)
    assert (outward > 0).all()  # not inside out
    cover = next(p for p in parts if p.name == "bedding duvet")
    assert cover.points[:, 1].max() > m.top + b.ADDED_M and cover.points[:, 1].max() < size[2]


def test_a_thing_without_a_flat_top_has_no_mattress():
    found = dress.shape(glb((0.4, 1.2, 0.4, 0, 0)))
    with pytest.raises(b.NoMattress):
        b.find(found[0], found[1], found[2][:2])


def test_what_a_person_corrects_is_used_and_nonsense_is_refused():
    _, made, size = bed(1.52)
    found = dress.shape(model(made))
    m = b.Mattress(-0.6, 0.6, -0.9, 0.9, 0.5)
    lower = b.dress(found[0], found[2], m, b.Look())
    assert everything(lower)[:, 0].max() < 0.75
    with pytest.raises(ValueError, match="too small"):
        b.dress(found[0], found[2], b.Mattress(-0.2, 0.2, -0.9, 0.9, 0.5), b.Look())
    with pytest.raises(ValueError, match="no room"):
        b.dress(found[0], found[2], b.Mattress(-0.7, 0.7, -0.9, 0.9, size[2]), b.Look())
    with pytest.raises(ValueError, match="no colour"):
        b.hex_colour("#12345g")
    with pytest.raises(ValueError, match="pillows"):
        b.dress(found[0], found[2], m, b.Look("white", 3))


def test_the_file_names_every_piece_and_says_what_the_bed_is_shown_with():
    _, made, _ = bed(1.52)
    found = dress.shape(model(made))
    data = b.write(b.dress(found[0], found[2], b.find(found[0], found[1], found[2][:2]), b.Look("dusty_blue", 2)))
    gltf, binary = mesh.read_glb(data)
    assert gltf["asset"]["extras"]["shown_with"] == ["bedding"] and not mesh.external_resources(gltf)
    assert [n["name"] for n in gltf["nodes"]] == ["bedding duvet", "bedding duvet fold", "bedding pillow 1", "bedding pillow 2"]
    assert len(data) < 500_000 and binary is not None


@pytest.mark.skipif(not REAL, reason="no real beds on this computer (REAL_BEDS)")
@pytest.mark.parametrize("path", REAL, ids=[p.name[:8] for p in REAL])
def test_real_beds(path):
    found = dress.shape(path.read_bytes())
    m = b.find(found[0], found[1], found[2][:2])
    assert m.width > 0.8 * (found[2][0] - 0.25) and m.length > 0.8 * (found[2][1] - 0.3)
    for look in (b.Look("white", 2), b.Look("sage", 4), b.Look("grey", 0)):
        lies_well(found, b.dress(found[0], found[2], m, look), m, found[2])


# ------------------------------------------------------------------------------ on a model, through the page


@pytest.fixture
def a_bed(client, A, make_product, db):
    from sqlalchemy import text

    from test_pieces import check, upload

    _, made, size = bed(1.52)
    with db.begin() as conn:
        category = conn.execute(text("INSERT INTO public.categories (name, slug, placement_type) VALUES ('Beds', 'bed_double', 'floor') RETURNING id")).scalar_one()
    product = make_product(title="Harold Bed", width=round(size[0] * 100, 1), depth=round(size[1] * 100, 1), height=round(size[2] * 100, 1))["id"]
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET category_id = :c WHERE id = :i"), {"c": category, "i": product})
    seen = check(client, A, upload(client, A, product, model(made)))
    assert seen["status"] == "in_review", seen
    return seen["id"]


@pytest.fixture
def quick_dress(request, monkeypatch):
    """Without Node: the bare file and the bedding side by side is all these tests ask for."""
    from naqshkaar_dashboard import webmodel

    def same(light, extra):
        gltf, binary = mesh.read_glb(light)
        gltf["asset"] = {**gltf["asset"], "extras": {**(gltf["asset"].get("extras") or {}), "shown_with": ["bedding"], "bytes": len(extra)}}
        lo, hi = dress.shape(light)[0].min(axis=0), dress.shape(light)[0].max(axis=0)
        return mesh.write_glb(gltf, binary), {"triangles": 99, "min": lo.tolist(), "max": hi.tolist()}

    monkeypatch.setattr(webmodel, "dress", same)


def test_dressing_changes_only_the_apps_file_and_can_be_taken_back(client, A, a_bed, quick_dress):
    info = client.get(f"/api/assets/{a_bed}/bedding", headers=A).json()
    assert not info["on"] and info["pillows"] == 2 and info["problem"] is None and info["mattress"]["top"] == pytest.approx(0.55, abs=0.012)
    preview = client.post(f"/api/assets/{a_bed}/bedding/preview", headers=A, json={"colour": "sage", "pillows": 4})
    assert preview.status_code == 200 and mesh.read_glb(preview.content)[0]["asset"]["extras"]["shown_with"] == ["bedding"]
    before = client.get(f"/api/assets/{a_bed}", headers=A).json()
    original = client.get(before["file_url"], headers=A).content
    bare = client.get(before["web_file_url"], headers=A).content
    dressed = client.put(f"/api/assets/{a_bed}/bedding", headers=A, json={"colour": "sage", "pillows": 4}).json()
    assert dressed["bedding"]["colour"] == "#a7b196" and dressed["web_file_url"] != before["web_file_url"] and dressed["web_is_current"]
    assert mesh.read_glb(client.get(dressed["web_file_url"], headers=A).content)[0]["asset"]["extras"]["shown_with"] == ["bedding"]
    assert client.get(dressed["file_url"], headers=A).content == original  # the fitted file is as it was
    assert client.get(info["bare_url"], headers=A).content == bare
    back = client.put(f"/api/assets/{a_bed}/bedding", headers=A).json()
    assert back["bedding"] is None and client.get(back["web_file_url"], headers=A).content == bare


def test_a_new_app_version_and_a_new_check_keep_the_bedding(client, A, a_bed, quick_dress):
    from helpers import do_task
    from test_pieces import check

    client.put(f"/api/assets/{a_bed}/bedding", headers=A, json={"colour": "#112233", "pillows": 2, "mattress": {
        "left": -0.7, "right": 0.7, "back": -0.95, "front": 0.95, "top": 0.54}})  # fmt: skip
    assert client.get(f"/api/assets/{a_bed}/bedding", headers=A).json()["by_hand"]
    task = client.post("/api/assets/remake-light", headers=A, json={"asset_ids": [a_bed]}).json()["task"]
    do_task(client, A, task["id"])
    seen = client.get(f"/api/assets/{a_bed}", headers=A).json()
    assert next(c for c in seen["checks"] if c["code"] == "bedding")["outcome"] == "pass" and seen["bedding"]["colour"] == "#112233"
    client.post(f"/api/assets/{a_bed}/turn", headers=A, json={"degrees": 180})
    turned = check(client, A, a_bed)
    assert turned["bedding"]["pillows"] == 2 and next(c for c in turned["checks"] if c["code"] == "bedding")
    assert not client.get(f"/api/assets/{a_bed}/bedding", headers=A).json()["by_hand"]  # its edges are found anew


def test_only_beds_are_dressed_and_wrong_wishes_are_refused(client, A, a_bed, make_product, quick_dress):
    from test_pieces import check, upload

    sofa = check(client, A, upload(client, A, make_product()["id"], glb((1.194, 0.711, 0.711, 0, 0))))["id"]
    assert client.get(f"/api/assets/{sofa}/bedding", headers=A).status_code == 409
    for wish in ({"colour": "red; }"}, {"pillows": 3}, {"mattress": {"left": 1, "right": 0, "back": 0, "front": 1, "top": 0.5}}, {"mattress": {"left": 0}}):
        answer = client.put(f"/api/assets/{a_bed}/bedding", headers=A, json=wish)
        assert answer.status_code == 422, (wish, answer.text)
    assert client.get(f"/api/assets/{a_bed}", headers=A).json()["bedding"] is None


@pytest.mark.node
def test_the_real_tool_puts_named_nodes_beside_the_model():
    from naqshkaar_dashboard import webmodel

    _, made, size = bed(1.52)
    light, _ = webmodel.build(model(made))
    found = dress.shape(webmodel.decode(light))
    extra, _ = dress.make(found, b.Look("sage", 2), None)
    data, info = webmodel.dress(light, extra)
    assert info["shown_with"] == ["bedding"] and info["version"] == webmodel.version()
    assert np.subtract(info["max"], info["min"]) == pytest.approx((size[0], size[2], size[1]), abs=0.005)
    gltf = mesh.read_glb(data)[0]
    assert {n["name"] for n in gltf["nodes"] if n.get("name", "").startswith("bedding")} == {
        "bedding duvet", "bedding duvet fold", "bedding pillow 1", "bedding pillow 2"}  # fmt: skip
    assert "KHR_draco_mesh_compression" in gltf["extensionsRequired"] and len(gltf["buffers"]) == 1
