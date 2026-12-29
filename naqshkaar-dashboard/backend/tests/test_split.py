"""Cutting the model of a set: whole pieces, closed cuts, loose bits, textures as they were."""

import io

import numpy as np
import pytest
import trimesh
from PIL import Image

from naqshkaar_dashboard import mesh, split
from naqshkaar_dashboard.services.assets import _load_scene
from test_parts import BED, TABLE


def glb(*boxes, texture=True) -> bytes:
    """Boxes given as (width, height, depth, x, z), standing on the floor, in one file with one picture."""
    scene = trimesh.Scene()
    picture = Image.fromarray(np.random.default_rng(3).integers(0, 255, (64, 64, 3), dtype=np.uint8))
    for n, (w, h, d, x, z) in enumerate(boxes):
        box = trimesh.creation.box(extents=(w, h, d))
        box.apply_translation((x, h / 2, z))
        for _ in range(3):
            box = box.subdivide()
        if texture:
            uv = np.random.default_rng(n).random((len(box.vertices), 2))
            box.visual = trimesh.visual.TextureVisuals(uv=uv, image=picture)
        scene.add_geometry(box, node_name=f"b{n}")
    return scene.export(file_type="glb")


def size(data: bytes) -> tuple[float, ...]:
    scene, _ = _load_scene(data)
    return tuple(round(float(v), 4) for v in scene.extents)


def solid(data: bytes) -> trimesh.Trimesh:
    found = _load_scene(data)[0].to_mesh()
    found.merge_vertices(merge_tex=True, merge_norm=True)
    return found


SET = ((0.45, 0.5, 0.4, -1.27, -0.8), (1.93, 1.2, 2.1, 0, 0), (0.45, 0.5, 0.4, 1.27, -0.8))


def test_three_boxes_apart_become_two_pieces_and_two_equal_tables_give_one_model():
    gltf, binary = mesh.read_glb(glb(*SET))
    made = split.cut(gltf, binary, [0.18, 0.82], [], [["side table", "king bed", "side table"]])
    assert set(made) == {"side table", "king bed"}
    assert size(made["king bed"]) == (1.93, 1.2, 2.1) and size(made["side table"]) == (0.45, 0.5, 0.4)
    assert solid(made["king bed"]).is_watertight  # nothing was cut, nothing was lost


def test_the_picture_of_the_texture_is_copied_byte_for_byte():
    gltf, binary = mesh.read_glb(glb(*SET))
    made = split.cut(gltf, binary, [0.18, 0.82], [], [["side table", "king bed", None]])
    theirs, ours = mesh.image_bytes(gltf, binary, 0), mesh.read_glb(made["king bed"])
    assert mesh.image_bytes(*ours, 0) == theirs and Image.open(io.BytesIO(theirs)).size == (64, 64)


def test_a_cut_through_solid_material_is_closed_on_both_sides():
    gltf, binary = mesh.read_glb(glb((2.0, 0.6, 0.8, 0, 0)))
    made = split.cut(gltf, binary, [0.3], [], [["left", "right"]])
    left, right = solid(made["left"]), solid(made["right"])
    assert left.is_watertight and right.is_watertight
    assert left.volume == pytest.approx(0.3 * 2 * 0.6 * 0.8, rel=1e-3) and right.volume == pytest.approx(0.7 * 2 * 0.6 * 0.8, rel=1e-3)
    assert size(made["left"])[0] == pytest.approx(0.6, abs=1e-3)


def test_a_grid_of_cuts_and_a_part_nobody_wants():
    gltf, binary = mesh.read_glb(glb((1.8, 0.5, 2.0, 0, 0), (1.2, 0.4, 0.4, 0, 1.35)))
    made = split.cut(gltf, binary, [], [0.8], [["bed"], ["bench"]])
    assert size(made["bed"]) == (1.8, 0.5, 2.0) and size(made["bench"]) == (1.2, 0.4, 0.4)
    assert set(split.cut(gltf, binary, [], [0.8], [["bed"], [None]])) == {"bed"}
    across = split.cut(gltf, binary, [0.5], [0.8], [["bed", "bed"], ["bench", "bench"]])  # one piece over two cells: whole
    assert size(across["bed"]) == (1.8, 0.5, 2.0) and solid(across["bed"]).is_watertight


def test_loose_bits_go_to_the_piece_whose_middle_is_nearest():
    knob = (0.03, 0.03, 0.03, 0.99, -0.8)  # just outside the bed's side of the cut, a knob that touches nothing
    gltf, binary = mesh.read_glb(glb(*SET, knob))
    made = split.cut(gltf, binary, [0.18, 0.82], [], [["side table", "king bed", "side table #2"]])
    count = {k: len(solid(v).split(only_watertight=False)) for k, v in made.items()}
    assert count == {"side table": 1, "king bed": 1, "side table #2": 2}


def test_a_loose_bit_under_a_large_piece_stays_with_it_however_near_a_small_one_is():
    foot = (0.05, 0.05, 0.05, 0.9, -0.8)  # under the bed's corner, much nearer to the table's middle
    raised = [(1.93, 1.2, 2.1, 0, 0)]
    gltf, binary = mesh.read_glb(glb((0.45, 0.5, 0.4, -1.27, -0.8), *raised, (0.45, 0.5, 0.4, 1.27, -0.8), foot))
    made = split.cut(gltf, binary, [0.18, 0.82], [], [["side table", "king bed", "side table #2"]])
    assert len(solid(made["king bed"]).split(only_watertight=False)) == 2 and size(made["side table #2"]) == (0.45, 0.5, 0.4)


def test_a_piece_that_only_leans_over_the_cut_stays_whole():
    gltf, binary = mesh.read_glb(glb(*SET))
    made = split.cut(gltf, binary, [0.187, 0.813], [], [["side table", "king bed", "side table"]])
    assert size(made["king bed"]) == (1.93, 1.2, 2.1)


@pytest.mark.parametrize(
    ("x", "names", "words"),
    [([0.5, 0.505], [["a", "b", "c"]], "apart"), ([1.2], [["a", "b"]], "inside"), ([0.5], [["a"]], "name"),
     ([0.02], [["nothing", "bed"]], "nothing where")],
)  # fmt: skip
def test_cuts_that_make_no_sense_are_refused(x, names, words):
    gltf, binary = mesh.read_glb(glb((1.0, 0.5, 0.5, 0.5, 0), (0.001, 0.0005, 0.0005, -0.5, 0)))
    with pytest.raises(ValueError, match=words):
        split.cut(gltf, binary, x, [], names)


def test_cuts_are_suggested_at_the_gaps_and_named():
    points = np.asarray(solid(glb(*SET)).sample(40_000, seed=1))
    found = split.suggest(points, [BED, TABLE])
    assert found.how == "gaps" and found.names == [["side table", "king bed", "side table"]]
    left_gap = ((-1.27 + 0.225) + -0.965) / 2  # between the table's right side and the bed's left
    assert found.x[0] == pytest.approx((left_gap + 1.495) / 2.99, abs=0.01) and found.z == []


def test_without_a_gap_the_listed_widths_say_where():
    points = np.asarray(solid(glb((2.93, 0.6, 2.1, 0, 0))).sample(20_000, seed=1))
    found = split.suggest(points, [BED, TABLE])
    assert found.how == "sizes" and found.names == [["side table", "king bed", "side table"]]
    assert found.x == pytest.approx([(45 + 2.5) / 293, 1 - (45 + 2.5) / 293], abs=0.003)


def test_without_sizes_only_real_gaps_are_offered():
    points = np.asarray(solid(glb(*SET)).sample(40_000, seed=1))
    found = split.suggest(points, [BED, {"name": "Side table", "category": "nightstand", "quantity": 2}])
    assert len(found.x) == 2 and found.names == [[None, None, None]]


def test_the_drawings_are_as_wide_as_the_model():
    from naqshkaar_dashboard import quality

    surface = quality.sample(_load_scene(glb(*SET))[0], 260_000)
    front = split.picture(surface.points, surface.normals, surface.colour, from_above=False)
    above = split.picture(surface.points, surface.normals, surface.colour, from_above=True)
    assert front.width == above.width == 480 and front.height == pytest.approx(480 * 1.2 / 2.99, abs=2)
    seen = np.asarray(front.convert("L")) < 250
    assert not seen[: front.height // 3, :60].any() and seen[-20:, 8:60].mean() > 0.9  # a table is low, at the left
