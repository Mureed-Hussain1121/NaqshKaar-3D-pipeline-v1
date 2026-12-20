"""Fitting limits, what is measured on a model, flat products, and the real light-file tool."""

import io
import json
import shutil

import numpy as np
import pytest
import trimesh
from PIL import Image, ImageDraw

from naqshkaar_dashboard import flat, mesh, quality, webmodel
from naqshkaar_dashboard.config import BACKEND_ROOT, Settings, get_settings

needs_node = [
    pytest.mark.node,
    pytest.mark.skipif(
        not shutil.which("node") or not (BACKEND_ROOT.parent / "webmodel" / "node_modules").is_dir(),
        reason="run `npm ci` in naqshkaar-dashboard/webmodel",
    ),
]


def part(extents, at=(0, 0, 0), colour=(150, 40, 40), metallic=0.0, texture_px=64):
    box = trimesh.creation.box(extents=extents)
    vertices, faces = box.vertices[box.faces].reshape(-1, 3), np.arange(len(box.faces) * 3).reshape(-1, 3)
    out = trimesh.Trimesh(vertices, faces, process=False)
    uv = (vertices[:, :2] - vertices[:, :2].min(axis=0)) / np.ptp(vertices[:, :2], axis=0)
    material = trimesh.visual.material.PBRMaterial(
        baseColorTexture=Image.new("RGB", (texture_px, texture_px), colour), metallicFactor=metallic, roughnessFactor=0.8
    )
    out.visual = trimesh.visual.TextureVisuals(uv=uv, material=material)
    out.apply_translation(at)
    return out


def scene_of(*parts):
    data = trimesh.Scene(list(parts)).export(file_type="glb")
    return trimesh.load(io.BytesIO(data), file_type="glb", force="scene")


# ---------------------------------------------------------------- fitting


def plan(extents, **size):
    hi = np.array(extents, float)
    return mesh.plan_fit(np.zeros(3), hi, yaw_deg=0, **size)


def test_the_limits_are_1_08_and_1_15():
    s = Settings(_env_file=None)
    assert (s.distortion_warn, s.distortion_fail) == (1.08, 1.15)


def test_scaling_evenly_then_correcting_each_axis_reaches_the_exact_size():
    p = plan((1.0, 0.5, 0.5), width=2.1, depth=1.0, height=1.0)
    assert p.distortion == pytest.approx(1.05)
    assert p.even == pytest.approx((2.1 * 2.0) ** 0.5)
    for axis, factor in p.factors.items():
        assert p.even * p.correction[axis] == pytest.approx(factor)
    assert max(p.correction.values()) == pytest.approx(1 / min(p.correction.values()))  # the stretch is shared


def test_the_quarter_turn_with_the_least_stretch_is_chosen_and_a_square_is_left_alone():
    turn = lambda e, **s: mesh.best_quarter_turn(np.zeros(3), np.array(e, float), **s)  # noqa: E731
    assert turn((0.5, 0.5, 1.0), width=2.0, depth=1.0, height=1.0) == 90
    assert turn((1.0, 0.5, 0.5), width=2.0, depth=1.0, height=1.0) == 0
    assert turn((1.0, 0.5, 1.005), width=1.0, depth=1.0, height=0.5) == 0


# ---------------------------------------------------------------- materials


def test_only_the_marked_part_counts_as_metal():
    s = scene_of(part((1, 1, 1)), part((1, 1, 1), at=(3, 0, 0), metallic=1.0))
    assert quality.metal_share(quality.sample(s)) == pytest.approx(0.5, abs=0.02)


@pytest.mark.parametrize(("material", "category", "metal"), [
    ("Metal", "coffee_table", True), ("Stainless Steel", "chair", True), ("Wood, metal legs", "desk", False),
    ("Velvet", "sofa", False), (None, "sofa", False), (None, "wardrobe_steel", True),
])  # fmt: skip
def test_a_product_is_metal_only_when_the_store_names_nothing_else(material, category, metal):
    assert quality.is_metal_product(material, category) is metal


def test_taking_metal_away_changes_no_colour_and_no_texture():
    before, _ = mesh.read_glb(trimesh.Scene([part((1, 1, 1), metallic=1.0)]).export(file_type="glb"))
    after = mesh.without_metal(before)
    assert [m["pbrMetallicRoughness"]["metallicFactor"] for m in after["materials"]] == [0.0]
    for m in (before["materials"][0], after["materials"][0]):
        m["pbrMetallicRoughness"].pop("metallicFactor", None)
    assert before == after


# ---------------------------------------------------------------- loose pieces and floors


def test_legs_that_touch_belong_and_a_thing_in_the_air_does_not():
    seat, leg = part((1, 0.4, 0.6), at=(0, 0.4, 0)), part((0.05, 0.195, 0.05), at=(0.4, 0.0975, 0.2))
    assert quality.loose_pieces(scene_of(seat, leg))["share"] == 0.0  # 5 mm below the seat: still a leg
    loose = quality.loose_pieces(scene_of(seat, leg, part((0.3, 0.3, 0.3), at=(1.0, 0.5, 0))))
    assert loose["count"] == 1 and 0.1 < loose["share"] < 0.4


def test_a_floor_under_thin_legs_is_seen_and_a_solid_base_is_not():
    top = part((1, 0.05, 1), at=(0, 0.6, 0))
    legs = [part((0.05, 0.6, 0.05), at=(x, 0.3, z)) for x in (-0.45, 0.45) for z in (-0.45, 0.45)]
    floor = part((1, 0.005, 1), at=(0, 0.0025, 0))
    assert not quality.floor_plate(quality.sample(scene_of(top, *legs)))
    assert quality.floor_plate(quality.sample(scene_of(top, *legs, floor)))
    assert not quality.floor_plate(quality.sample(scene_of(part((1, 2, 0.6), at=(0, 1, 0)))))  # a wardrobe


# ---------------------------------------------------------------- colour


def test_the_same_colour_is_close_another_colour_is_far_and_black_is_noticed():
    red = Image.new("RGBA", (100, 100), (150, 40, 40, 255))
    same, blue = scene_of(part((1, 1, 1))), scene_of(part((1, 1, 1), colour=(40, 60, 160)))
    s = Settings(_env_file=None)
    assert quality.colour_difference(quality.sample(same), red) < 2
    assert quality.colour_difference(quality.sample(blue), red) > s.colour_fail
    black = quality.sample(scene_of(part((1, 1, 1), colour=(5, 5, 6))))
    assert quality.blackness(black) == 1.0 and quality.photo_blackness(red) == 0.0


# ---------------------------------------------------------------- flat products


def box_of(data):
    scene = trimesh.load(io.BytesIO(data), file_type="glb", force="scene")
    return np.asarray(scene.bounds)


def test_a_rug_lies_and_a_mirror_stands_at_exactly_the_listed_size():
    img, mask = Image.new("RGB", (400, 300), (90, 20, 20)), Image.new("L", (400, 300), 255)
    corners = flat.find_corners(mask)
    lo, hi = box_of(flat.build("rug", img, mask, corners, width=2.0, depth=1.5, height=0.01))
    assert np.allclose(hi - lo, [2.0, 0.01, 1.5]) and lo[1] == 0
    lo, hi = box_of(flat.build("mirror", img, mask, corners, width=0.6, depth=0.03, height=0.9))
    assert np.allclose(hi - lo, [0.6, 0.9, 0.03]) and lo[1] == 0
    with pytest.raises(ValueError):
        flat.build("rug", img, mask, corners, width=2.0, depth=1.5, height=0)


def test_a_photo_taken_at_an_angle_is_straightened():
    img, mask = Image.new("RGB", (400, 300), "white"), Image.new("L", (400, 300), 0)
    quad = [(100, 50), (320, 80), (350, 260), (60, 240)]
    ImageDraw.Draw(img).polygon(quad, fill=(20, 20, 160))
    ImageDraw.Draw(mask).polygon(quad, fill=255)
    corners = flat.find_corners(mask)
    for (x, y), (ex, ey) in zip(corners, quad, strict=True):
        assert abs(x * 400 - ex) < 3 and abs(y * 300 - ey) < 3
    out = np.asarray(flat.straighten(img, corners, 1.5))
    assert out.shape[1] / out.shape[0] == pytest.approx(1.5, abs=0.02)
    inner = out[8:-8, 8:-8]
    assert (np.abs(inner.astype(int) - [20, 20, 160]).max(axis=-1) < 12).all()  # no white corner is left


def test_a_round_rug_keeps_its_outline():
    img, mask = Image.new("RGB", (300, 300), (90, 20, 20)), Image.new("L", (300, 300), 0)
    ImageDraw.Draw(mask).ellipse((20, 20, 280, 280), fill=255)
    gltf, _ = mesh.read_glb(flat.build("rug", img, mask, flat.find_corners(mask), width=2, depth=2, height=0.02))
    assert {m.get("alphaMode") for m in gltf["materials"]} == {"MASK"}


@pytest.mark.parametrize("corners", [
    [[0, 0], [1, 0], [1, 1]], [[0, 0], [1, 1], [1, 0], [0, 1]], [[0, 0], [0, 1], [1, 1], [1, 0]],
    [[0, 0], [2, 0], [1, 1], [0, 1]], [[0, 0], [float("nan"), 0], [1, 1], [0, 1]],
])  # fmt: skip
def test_corners_that_make_no_sense_are_refused(corners):
    with pytest.raises(ValueError):
        flat.check_corners(corners)


# ---------------------------------------------------------------- the real light-file tool


def detailed(n=6):
    """About 160,000 triangles with a texture: heavier than the app should get."""
    ball = trimesh.creation.icosphere(subdivisions=n)
    ball = ball.subdivide() if len(ball.faces) < 100_000 else ball
    ball.apply_scale([0.6, 0.35, 0.3])
    uv = np.stack([np.arctan2(ball.vertices[:, 2], ball.vertices[:, 0]) / (2 * np.pi) + 0.5, ball.vertices[:, 1] + 0.5], 1)
    noise = np.random.default_rng(0).integers(0, 255, (256, 256, 3), dtype=np.uint8)
    material = trimesh.visual.material.PBRMaterial(
        baseColorTexture=Image.fromarray(noise).resize((3000, 3000)), metallicFactor=0.0
    )
    ball.visual = trimesh.visual.TextureVisuals(uv=uv, material=material)
    return trimesh.Scene(ball).export(file_type="glb")


def fabric(size=1024):
    """A box in a fine, quiet weave, like the jute and linen of the stores' sofas."""
    y, x = np.mgrid[:size, :size]
    weave = 5 * np.sin(x * 2.1) * np.cos(y * 1.9) + np.random.default_rng(0).normal(0, 2, (size, size))
    box = part((1.2, 0.7, 0.7))
    box.visual.material.baseColorTexture = Image.fromarray(
        np.clip(np.array([150, 120, 100]) + weave[..., None], 0, 255).astype(np.uint8)
    )
    return box


class TestRealTool:
    pytestmark = needs_node

    def test_a_heavy_model_becomes_light_at_the_same_size_in_plain_floats(self):
        source = detailed()
        gltf, binary = mesh.read_glb(source)
        turn = mesh.plan_fit(*box_of(source), width=1.8, depth=0.9, height=0.8, yaw_deg=90).matrix
        light, info = webmodel.build(mesh.write_glb(mesh.wrap_scene(gltf, turn), binary))
        assert 60_000 <= info["triangles"] <= 100_000 and len(light) < 6 * 1024**2
        assert np.allclose(np.subtract(info["max"], info["min"]), [1.8, 0.8, 0.9], atol=0.004)
        assert [t["type"] for t in info["textures"]] == ["image/webp"] and info["textures"][0]["size"] == [2048, 2048]
        out, _ = mesh.read_glb(light)
        assert set(out["extensionsRequired"]) == {"KHR_draco_mesh_compression", "EXT_texture_webp"}
        for m in out["meshes"]:
            for p in m["primitives"]:
                at = out["accessors"][p["attributes"]["POSITION"]]
                assert at["componentType"] == 5126 and not at.get("normalized") and len(at["min"]) == 3  # float
        assert all("matrix" not in n and "scale" not in n for n in out["nodes"])  # metres in the vertices themselves

    @pytest.mark.parametrize(("extents", "person"), [((2.1, 0.8, 0.95), 0), ((0.95, 0.8, 2.1), 0), ((2.1, 0.8, 0.95), 180)])
    def test_the_fitted_and_the_light_file_have_the_listed_size_whichever_way_it_lay(self, extents, person):
        """The app reads both from the same numbers (`read_glb`): within 5 mm or 1 %."""
        box = trimesh.creation.box(extents=extents)
        box.apply_translation((3, 1, -2))
        source = trimesh.Scene(box).export(file_type="glb")
        size = {"width": 2.0, "depth": 0.9, "height": 0.8}
        auto = mesh.best_quarter_turn(*box_of(source), **size)
        assert auto == (90 if extents[0] < extents[2] else 0)
        gltf, binary = mesh.read_glb(source)
        fitted = mesh.write_glb(mesh.wrap_scene(gltf, mesh.plan_fit(*box_of(source), **size, yaw_deg=auto + person).matrix), binary)
        light, _ = webmodel.build(fitted)
        for data in (fitted, webmodel.decode(light)):
            low, high = box_of(data)
            for measured, listed in zip(high - low, (2.0, 0.8, 0.9), strict=True):
                assert abs(measured - listed) <= mesh.tolerance_m(listed)
            assert low[1] == pytest.approx(0, abs=0.005) and (low + high)[[0, 2]] == pytest.approx([0, 0], abs=0.005)

    def test_the_light_file_keeps_the_weave_of_a_fabric(self, monkeypatch):
        source = trimesh.Scene(fabric()).export(file_type="glb")
        _, info = webmodel.build(source)
        assert info["detail_kept"] >= get_settings().web_detail_min
        monkeypatch.setattr(get_settings(), "web_quality", 88)  # as it was: the weave was gone
        _, before = webmodel.build(source)
        assert before["detail_kept"] < get_settings().web_detail_min

    def test_a_plain_surface_has_no_detail_to_lose_and_metal_is_kept_smaller(self):
        box = fabric(size=2048)
        box.visual.material.metallicRoughnessTexture = box.visual.material.baseColorTexture
        soft = np.full((2048, 2048, 3), (120, 110, 100), np.uint8) + np.linspace(0, 30, 2048).astype(np.uint8)[:, None, None]
        box.visual.material.baseColorTexture = Image.fromarray(soft)
        _, info = webmodel.build(trimesh.Scene(box).export(file_type="glb"))
        assert info["detail_kept"] == 1 and sorted(t["size"][0] for t in info["textures"]) == [1024, 2048]

    def test_a_compressed_model_can_be_unpacked_and_measured(self):
        light, info = webmodel.build(trimesh.Scene(part((1, 2, 3))).export(file_type="glb"))
        assert mesh.is_packed(mesh.read_glb(light)[0])
        plain = webmodel.decode(light)
        assert not mesh.is_packed(mesh.read_glb(plain)[0])
        lo, hi = box_of(plain)
        assert np.allclose(hi - lo, [1, 2, 3], atol=1e-3) and info["triangles"] == 12

    def test_a_flat_product_survives_it(self):
        img, mask = Image.new("RGB", (300, 300), (90, 20, 20)), Image.new("L", (300, 300), 0)
        ImageDraw.Draw(mask).ellipse((20, 20, 280, 280), fill=255)
        data = flat.build("rug", img, mask, flat.find_corners(mask), width=2, depth=2, height=0.02)
        _, info = webmodel.build(data)
        assert np.allclose(np.subtract(info["max"], info["min"]), [2, 0.02, 2], atol=1e-3)

    def test_rubbish_is_a_clear_error(self):
        with pytest.raises(webmodel.WebModelError):
            webmodel.build(b"glTF" + json.dumps({}).encode())
