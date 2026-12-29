"""Finding the photo's angle, the offered correction of the paint, metal parts and glass, with made-up models."""

import io

import numpy as np
import pytest
import trimesh
from PIL import Image
from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import claim
from naqshkaar_dashboard import materials, mesh, paint, photo_match, quality, serializers, webmodel
from naqshkaar_dashboard.cutout import to_lab
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset
from naqshkaar_dashboard.services import assets, flow
from naqshkaar_dashboard.storage import get_storage
from test_pictures import FakeRemover, shop  # noqa: F401 - a fixture
from test_protocol_v2 import WORKER2, complete, run, send
from test_quality import needs_node, part, scene_of

FABRIC, WOOD, STEEL = (120, 60, 50), (190, 150, 100), (200, 200, 205)


def chair(fabric=FABRIC, legs=WOOD, legs_metal=0.0, fabric_metal=0.0):
    return [part((0.5, 0.08, 0.5), (0, 0.45, 0), fabric, fabric_metal), part((0.5, 0.5, 0.06), (0, 0.72, -0.22), fabric, fabric_metal),
            *[part((0.07, 0.42, 0.07), (x, 0.21, z), legs, legs_metal) for x in (-0.2, 0.2) for z in (-0.2, 0.2)],
            part((0.06, 0.2, 0.4), (0.22, 0.58, 0), fabric, fabric_metal)]  # fmt: skip  # one arm: no mirror twin


def photo_of(parts, view, size=420):
    """A picture of the parts from that angle, with space around it like a cut-out has."""
    surface = quality.sample(scene_of(*parts), 300_000)
    xy = photo_match.project(surface.points, view)[0]
    low, span = xy.min(axis=0), np.ptp(xy, axis=0)
    scale = 1 / span.max()
    match = photo_match.Match(view, 1.0, (-low[0] * scale, -low[1] * scale, scale))
    picture = photo_match.draw(surface, match, size)
    out = Image.new("RGBA", (size + 90, size + 70), (0, 0, 0, 0))
    out.paste(picture, (40, 30))
    return out


# ------------------------------------------------------------------------ the angle


@pytest.mark.parametrize("azimuth, elevation", [(0, 10), (28, 18), (-35, 8)])
def test_the_photos_angle_is_found(azimuth, elevation):
    photo = photo_of(chair(), photo_match.View(azimuth, elevation, 25))
    found = photo_match.find(quality.sample(scene_of(*chair()), 60_000), photo)
    assert found.overlap > 0.93
    assert abs(found.view.azimuth - azimuth) < 8 and abs(found.view.elevation - elevation) < 8
    assert found.elsewhere is None


def test_another_product_covers_the_photo_less():
    photo = photo_of(chair(), photo_match.View(25, 12, 25))
    wardrobe = quality.sample(scene_of(part((1.0, 2.0, 0.5), (0, 1.0, 0), WOOD)), 60_000)
    assert photo_match.find(wardrobe, photo).overlap < 0.8


def test_a_model_that_stands_the_wrong_way_round_is_noticed():
    photo = photo_of(chair(), photo_match.View(25, 12, 25))
    turned = scene_of(*chair())
    turned.apply_transform(mesh.yaw_matrix(180))
    found = photo_match.find(quality.sample(turned, 60_000), photo)
    assert found.elsewhere is not None and abs(found.view.azimuth) <= photo_match.FRONT + 3


def test_an_empty_cut_out_is_not_compared():
    with pytest.raises(ValueError, match="empty"):
        photo_match.find(quality.sample(scene_of(*chair()), 5_000), Image.new("RGBA", (50, 50), (0, 0, 0, 0)))


def test_what_is_behind_something_is_not_seen():
    surface = quality.sample(scene_of(part((1, 1, 0.1), (0, 0.5, 0.5)), part((0.5, 0.5, 0.1), (0, 0.5, -0.5))), 60_000)
    seen, _ = photo_match.visible(surface, photo_match.Match(photo_match.View(0, 0, 5), 1, (0.5, 0.5, 1.0)), 100)
    assert seen[surface.points[:, 2] > 0.54].mean() > 0.9
    assert seen[surface.points[:, 2] < -0.4].mean() < 0.03  # through pinholes between the points


# ------------------------------------------------------------------------ the paint


def compare(model, photo_parts, change=lambda p: p):
    view = photo_match.View(28, 18, 25)
    photo = change(photo_of(photo_parts, view))
    surface = quality.sample(scene_of(*model), 60_000)
    return paint.compare(surface, photo, photo_match.find(surface, photo))


def near(area, rgb):
    return np.linalg.norm(np.array(area["paint"]) - to_lab(np.array([rgb]))[0]) < 4


def test_each_colour_area_is_offered_its_own_shift():
    areas = compare(chair(fabric=(60, 30, 25)), chair(fabric=(120, 60, 50)))
    fabric = next(a for a in areas if near(a, (60, 30, 25)))
    legs = next(a for a in areas if near(a, WOOD))
    assert fabric["shift"][0] > 10  # lighter
    assert legs["shift"] is None and legs["why_not"]
    assert paint.offered(areas)


def test_a_photo_that_is_only_darker_offers_nothing():
    def shade(photo):
        data = np.asarray(photo).copy()
        data[..., :3] = (data[..., :3] * 0.85).astype(np.uint8)
        return Image.fromarray(data, "RGBA")

    assert not paint.offered(compare(chair(), chair(), shade))


def test_a_white_sofa_in_a_warm_room_stays_white():
    def lamp(photo):
        data = np.asarray(photo).copy()
        data[..., :3] = (data[..., :3] * (1.0, 0.94, 0.86)).astype(np.uint8)
        return Image.fromarray(data, "RGBA")

    white = (225, 224, 222)
    assert not paint.offered(compare(chair(fabric=white, legs=white), chair(fabric=white, legs=white), lamp))


def test_a_correction_is_limited():
    areas = compare(chair(fabric=(8, 8, 8)), chair(fabric=(230, 225, 220)))
    fabric = next(a for a in areas if near(a, (8, 8, 8)))
    assert fabric["shift"][0] == paint.MOST_LIGHT and fabric["limited"]


def test_an_area_the_photo_shows_in_several_colours_gets_no_offer():
    def pattern(photo):
        data = np.asarray(photo).copy()
        stripes = (np.arange(data.shape[1]) // 12) % 2 == 0
        data[:, stripes, :3] = (30, 90, 200)
        return Image.fromarray(data, "RGBA")

    areas = compare(chair(fabric=(60, 30, 25)), chair(), pattern)
    assert next(a for a in areas if near(a, (60, 30, 25)))["shift"] is None


def test_lab_goes_there_and_back():
    colours = np.array([[0, 0, 0], [255, 255, 255], [200, 30, 40], [12, 90, 60], [128, 128, 128]], dtype=float)
    assert np.abs(paint.from_lab(to_lab(colours)) - colours).max() < 0.6


def test_the_paint_shifts_and_the_grain_stays():
    rng = np.random.default_rng(1)
    weave = np.clip(np.array([60, 40, 35]) + rng.integers(-9, 10, (64, 64, 1)), 0, 255).astype(np.uint8)
    body = part((1, 1, 1))
    body.visual.material.baseColorTexture = Image.fromarray(weave)
    gltf, binary = mesh.read_glb(trimesh.Scene([body]).export(file_type="glb"))
    areas = [{"paint": list(to_lab(np.array([[60, 40, 35]]))[0]), "shift": [12.0, 0.0, 0.0]}]
    after, data = paint.repaint(gltf, binary, areas)
    old = np.asarray(Image.open(io.BytesIO(mesh.image_bytes(gltf, binary, 0))).convert("RGB"), dtype=float)
    new = np.asarray(Image.open(io.BytesIO(mesh.image_bytes(after, data, 0))).convert("RGB"), dtype=float)
    light = [to_lab(p.reshape(-1, 3))[:, 0] for p in (old, new)]
    assert np.median(light[1] - light[0]) == pytest.approx(12, abs=1)
    assert np.corrcoef(old[..., 0].ravel(), new[..., 0].ravel())[0, 1] > 0.98
    assert new.std() > 0.9 * old.std()
    assert gltf["images"][0]["bufferView"] != after["images"][0]["bufferView"]  # the given file is not touched
    trimesh.load(io.BytesIO(mesh.write_glb(after, data)), file_type="glb", force="scene")


# ------------------------------------------------------------------------ metal


def file_of(*parts):
    return mesh.read_glb(trimesh.Scene(list(parts)).export(file_type="glb"))


def test_real_metal_legs_stay_and_the_cloth_is_cleaned():
    # the generator marked the legs and, wrongly, one of the cushions
    parts = [part((1, 0.3, 1), (0, 0.6, 0), FABRIC), part((1, 0.3, 1), (0, 0.95, 0), (60, 90, 60), metallic=0.0),
             *[part((0.1, 0.45, 0.1), (x, 0.2, z), STEEL, 1.0) for x in (-0.4, 0.4) for z in (-0.4, 0.4)]]  # fmt: skip
    surface = quality.sample(scene_of(*parts))
    areas = materials.metal_areas(surface)
    assert len(areas) == 1 and np.linalg.norm(areas[0] - to_lab(np.array([STEEL]))[0]) < 4
    mixed = [part((1, 0.3, 1), (0, 0.6, 0), FABRIC, metallic=0.3), *parts[1:]]
    gltf, binary = materials.keep_metal(*file_of(*mixed), surface, areas)
    values = {m["pbrMetallicRoughness"]["metallicFactor"] for m in gltf["materials"]}
    assert values == {0.0, 1.0} or values == {0.0, None}
    back = trimesh.load(io.BytesIO(mesh.write_glb(gltf, binary)), file_type="glb", force="scene")
    after = quality.sample(back)
    steel = np.linalg.norm(after.colour - np.array(STEEL), axis=1) < 5
    assert (after.metallic[steel] > 0.9).all() and (after.metallic[~steel] == 0).all()


def test_metal_is_cleaned_inside_one_texture():
    body = part((1, 1, 1))
    colour = np.zeros((64, 64, 3), np.uint8)
    colour[:], colour[:, :12] = FABRIC, STEEL
    body.visual.material.baseColorTexture = Image.fromarray(colour)
    rough = np.zeros((32, 32, 3), np.uint8)
    rough[..., 1], rough[..., 2] = 180, 255  # everything marked as metal
    rough[:, 6:, 2] = np.where(np.arange(26) % 3 == 0, 255, 0)  # the cloth: here and there
    body.visual.material.metallicRoughnessTexture = Image.fromarray(rough)
    body.visual.material.metallicFactor = 1.0
    surface = quality.sample(scene_of(body))
    areas = materials.metal_areas(surface)
    assert len(areas) == 1
    gltf, binary = materials.keep_metal(*file_of(body), surface, areas)
    index = mesh.texture_image(gltf, gltf["materials"][0]["pbrMetallicRoughness"]["metallicRoughnessTexture"])
    after = np.asarray(Image.open(io.BytesIO(mesh.image_bytes(gltf, binary, index))))
    assert (after[:, :5, 2] == 255).all() and (after[:, 7:, 2] == 0).all()
    assert (after[..., 1] == 180).all()  # roughness as it was


def test_metal_everywhere_is_no_metal_part():
    surface = quality.sample(scene_of(*chair(legs_metal=1.0, fabric_metal=1.0)))
    assert materials.metal_areas(surface) == []


@pytest.mark.parametrize("material, named", [("Velvet, steel legs", True), ("Solid wood", False), (None, False)])
def test_only_the_store_can_say_that_there_is_metal(material, named):
    assert materials.names_metal_part(material) is named


# ------------------------------------------------------------------------ glass


def glass_table(top_alpha=70):
    """One mesh with one texture for glass and wood, see-through in the texture, opaque in the file: as TRELLIS.2 does."""
    top, legs = part((1.2, 0.02, 0.7), (0, 0.41, 0)), [part((0.06, 0.4, 0.06), (x, 0.2, z)) for x in (-0.5, 0.5) for z in (-0.3, 0.3)]
    for p, (low, high) in [(top, (0.05, 0.45)), *[(leg, (0.55, 0.95)) for leg in legs]]:
        p.visual.uv[:, 0] = low + p.visual.uv[:, 0] * (high - low)
    joined = trimesh.util.concatenate([trimesh.Trimesh(p.vertices, p.faces, process=False) for p in (top, *legs)])
    texture = np.zeros((128, 128, 4), np.uint8)
    texture[:, :64], texture[:, 64:] = (190, 215, 215, top_alpha), (*WOOD, 255)
    material = trimesh.visual.material.PBRMaterial(
        baseColorTexture=Image.fromarray(texture, "RGBA"), metallicFactor=0.0, roughnessFactor=0.3, alphaMode="OPAQUE")  # fmt: skip
    joined.visual = trimesh.visual.TextureVisuals(uv=np.concatenate([p.visual.uv for p in (top, *legs)]), material=material)
    return joined


def test_only_the_glass_faces_become_transparent():
    gltf, binary = file_of(glass_table())
    surface = quality.sample(scene_of(glass_table()))
    assert materials.see_through_share(surface) > 0.5
    after, data, faces = materials.make_glass(gltf, binary)
    assert faces == 12  # the top, all six sides of it
    primitives = after["meshes"][0]["primitives"]
    modes = [after["materials"][p["material"]].get("alphaMode", "OPAQUE") for p in primitives]
    assert modes == ["OPAQUE", "BLEND"]
    heights = []
    for p in primitives:
        at = mesh.read_accessor(after, data, p["attributes"]["POSITION"])
        heights.append(at[mesh.read_accessor(after, data, p["indices"])][:, 1].min())
    assert heights[0] == pytest.approx(0, abs=1e-6) and heights[1] == pytest.approx(0.4, abs=1e-6)
    assert "alphaMode" not in gltf["materials"][0] or gltf["materials"][0]["alphaMode"] == "OPAQUE"  # the given file stays


def test_a_texture_that_is_not_see_through_makes_no_glass():
    assert materials.make_glass(*file_of(glass_table(top_alpha=255)))[2] == 0


@pytest.mark.parametrize("texts, named", [(("Glass, wood",), True), ((None, "Nora Glass Coffee Table"), True), (("Fibreglass",), False)])
def test_only_the_store_can_say_that_there_is_glass(texts, named):
    assert materials.names_glass(*texts) is named


class TestLightFile:
    pytestmark = needs_node

    def test_glass_stays_see_through_and_the_rest_solid(self):
        gltf, binary, _ = materials.make_glass(*file_of(glass_table()))
        light, _ = webmodel.build(mesh.write_glb(gltf, binary))
        after, data = mesh.read_glb(light)
        assert sorted(m.get("alphaMode", "OPAQUE") for m in after["materials"]) == ["BLEND", "OPAQUE"]
        plain, data = mesh.read_glb(webmodel.decode(light))
        glass = next(m for m in plain["materials"] if m.get("alphaMode") == "BLEND")
        picture = Image.open(io.BytesIO(mesh.image_bytes(plain, data, mesh.texture_image(
            plain, glass["pbrMetallicRoughness"]["baseColorTexture"]))))  # fmt: skip
        r, g, b, a = picture.convert("RGBA").getpixel((32, 64))
        assert abs(a - 70) < 6 and abs(r - 190) < 8 and abs(g - 215) < 8

    def test_an_opaque_file_loses_its_hidden_transparency(self):
        light, _ = webmodel.build(mesh.write_glb(*file_of(glass_table())))
        plain, data = mesh.read_glb(webmodel.decode(light))
        picture = Image.open(io.BytesIO(mesh.image_bytes(plain, data, 0)))
        assert "A" not in picture.getbands() or picture.getchannel("A").getextrema() == (255, 255)


# ------------------------------------------------------------------------ in the check, and a person's decision


class Exact(FakeRemover):
    """Cuts out the red rectangle of `test_pictures.photo`, nothing more."""

    def masks(self, paths):
        out = []
        for path in paths:
            with Image.open(path) as img:
                out.append(Image.new("L", img.size, 0))
            out[-1].paste(255, (300, 300, 901, 801))
        return out


@pytest.mark.photo
class TestInTheCheck:
    """The test photo is a red rectangle of 600 by 500 pixels; the model is a box of that shape."""

    SIZE = (1.2, 1.0, 0.4)

    def checked(self, client, A, W, shop, make_product, colour, size=SIZE, material=None, title=None, model=None):  # noqa: F811
        product = make_product(width=size[0] * 100, depth=size[2] * 100, height=size[1] * 100, pictures=("plain.jpg",),
                               **({"title": title} if title else {}))  # fmt: skip
        with get_engine().begin() as conn:
            conn.execute(text("UPDATE public.products SET material = :m WHERE id = :p"), {"m": material, "p": product["id"]})
        run(shop, product, Exact())
        job = claim(client, W, WORKER2)
        data = trimesh.Scene(model or [part(size, colour=colour)]).export(file_type="glb")
        assert send(client, W, job, 0, data).status_code == 200
        assert complete(client, W, job).status_code == 200
        assets.check_pending(get_engine(), get_storage())
        return client.get("/api/review", headers=A).json()["items"][0]["candidates"][0] if model is None else self.last(product)

    def last(self, product):
        with Session(get_engine()) as s:
            return serializers.asset(s.query(Asset).filter_by(product_id=product["id"]).one())

    def test_a_model_darker_than_its_photo_is_corrected_only_when_a_person_says_so(self, client, A, W, shop, make_product):  # noqa: F811
        a = self.checked(client, A, W, shop, make_product, (70, 18, 18))
        assert a["photo_match"]["overlap"] > 0.95 and a["metrics"]["photo_overlap"] > 0.95
        assert next(c for c in a["checks"] if c["code"] == "photo_match")["outcome"] == "pass"
        assert a["photo_match"]["offered"] and a["photo_match"]["pictures"] == 3 and a["paint"] is None
        strip = Image.open(io.BytesIO(client.get(a["photo_picture_url"], headers=A).content)).convert("RGB")
        photo, now, then = (np.asarray(strip.getpixel((int((n + 0.5) * strip.width / 3), strip.height // 2)), float) for n in range(3))
        assert np.linalg.norm(then - photo) < 0.4 * np.linalg.norm(now - photo)
        assert a["status"] == "in_review"  # nothing happened by itself

        with Session(get_engine()) as s:
            generated = get_storage().path(s.get(Asset, a["id"]).glb_path).read_bytes()
        url = f"/api/assets/{a['id']}/paint"
        assert client.post(url, json={"use": True}).status_code in (401, 403)
        assert client.post(url, headers=A, json={"use": True}).json()["status"] == "received"
        assets.check_pending(get_engine(), get_storage())
        b = client.get(f"/api/assets/{a['id']}", headers=A).json()
        assert b["status"] == "in_review" and b["paint"]["by"] == "test admin" and not b["photo_match"]["offered"]
        assert b["metrics"]["colour_difference"] < a["metrics"]["colour_difference"]
        shown = quality.sample(trimesh.load(io.BytesIO(client.get(b["web_file_url"], headers=A).content), file_type="glb", force="scene"))
        assert np.linalg.norm(to_lab(shown.colour)[0] - to_lab(np.array([[150, 40, 40]]))[0]) < 8  # MOST_COLOUR is the limit
        assert client.post(url, headers=A, json={"use": True}).status_code == 409  # never twice

        assert client.post(url, headers=A, json={"use": False}).status_code == 200
        assets.check_pending(get_engine(), get_storage())
        c = client.get(f"/api/assets/{a['id']}", headers=A).json()
        assert c["paint"] is None and c["photo_match"]["offered"]
        with Session(get_engine()) as s:
            assert get_storage().path(s.get(Asset, a["id"]).glb_path).read_bytes() == generated

    def test_a_model_with_the_wrong_colours_waits_for_a_person_not_for_the_gpu(self, client, A, W, shop, make_product):  # noqa: F811
        a = self.checked(client, A, W, shop, make_product, (26, 4, 4))
        assert a["status"] == "in_review" and a["photo_match"]["offered"]
        assert "colour_match" in [n["code"] for n in a["notes"]]
        assert flow.after_checks(get_engine(), get_storage()) == 0
        [item] = client.get("/api/review", headers=A).json()["items"]
        assert item["step"]["action"] == "Review it"
        client.post(f"/api/assets/{a['id']}/paint", headers=A, json={"use": True})
        assets.check_pending(get_engine(), get_storage())
        after = client.get(f"/api/assets/{a['id']}", headers=A).json()
        assert after["status"] == "in_review", [c for c in after["checks"] if c["outcome"] == "fail"]

    def test_another_outline_is_a_warning_and_offers_no_colours(self, client, A, W, shop, make_product):  # noqa: F811
        a = self.checked(client, A, W, shop, make_product, (70, 18, 18), size=(0.3, 2.0, 0.3))
        check = next(c for c in a["checks"] if c["code"] == "photo_match")
        assert check["outcome"] == "warn" and not check["required"]
        assert not a["photo_match"]["offered"] and a["photo_match"]["areas"] == []
        assert client.post(f"/api/assets/{a['id']}/paint", headers=A, json={"use": True}).status_code == 409
        assert a["status"] == "in_review"  # it warns; a person decides

    def test_the_better_likeness_is_shown_first(self):
        like, unlike = (Asset(metrics={"photo_overlap": o, "texture_px": 2048}) for o in (0.93, 0.7))
        assert assets._score(like) > assets._score(unlike) + 10

    def test_metal_legs_and_a_glass_top_survive_the_check(self, client, A, W, shop, make_product):  # noqa: F811
        size = (1.2, 0.42, 0.7)
        table = glass_table()
        rough = np.zeros((128, 128, 3), np.uint8)
        rough[..., 1], rough[:, 64:, 2] = 90, 255  # the legs are metal
        rough[:, :64, 2] = (np.arange(64) % 5 == 0) * 255  # the glass: marked here and there
        table.visual.material.metallicRoughnessTexture = Image.fromarray(rough)
        table.visual.material.metallicFactor = 1.0
        a = self.checked(client, A, W, shop, make_product, None, size=size, material="Tempered glass, steel legs", model=[table])
        found = {c["code"]: c for c in a["checks"]}
        assert found["glass"]["outcome"] == "pass"
        after = quality.sample(trimesh.load(io.BytesIO(client.get(a["web_file_url"], headers=A).content), file_type="glb", force="scene"))
        legs = np.linalg.norm(after.colour - np.array(WOOD), axis=1) < 5
        assert (after.metallic[legs] > 0.9).mean() > 0.95
        if found["metallic"]["outcome"] == "warn":
            assert (after.metallic[~legs] < 0.1).mean() > 0.95
