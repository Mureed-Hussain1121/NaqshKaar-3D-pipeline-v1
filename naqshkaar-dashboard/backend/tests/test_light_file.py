"""The file for the app has the model's own colours, or it is not used (every sofa was yellow on 2026-12-21)."""

import io

import numpy as np
import pytest
import trimesh
from PIL import Image
from sqlalchemy.orm import Session

from helpers import stamped
from naqshkaar_dashboard import light_check, mesh, webmodel
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset
from naqshkaar_dashboard.services import assets
from naqshkaar_dashboard.storage import get_storage
from test_assets import checked, outcomes, upload
from test_cli import run
from test_quality import needs_node, part

SIZE = (1.194, 0.711, 0.711)
BROWN = (150, 100, 40)  # a low blue channel: taken for transparency, it made red and green burst


def painted(picture: Image.Image, mode: str = "OPAQUE", extents=SIZE) -> bytes:
    box = part(extents)
    box.visual.material.baseColorTexture = picture
    box.visual.material.alphaMode = mode
    return trimesh.Scene(box).export(file_type="glb")


def scene(data: bytes):
    if mesh.is_packed(mesh.read_glb(data)[0]):
        data = webmodel.decode(data)
    return trimesh.load(io.BytesIO(data), file_type="glb", force="scene")


def checkered(mode: str, colour, see_through: int = 255, size: int = 1500) -> Image.Image:
    """Two shades in large squares. With RGBA one half of them is as see-through as asked."""
    y, x = np.mgrid[:size, :size]
    light = ((x // 100 + y // 100) % 2).astype(bool)
    rgb = np.where(light[..., None], np.array(colour), np.array(colour) * 0.7).astype(np.uint8)
    if mode == "L":
        return Image.fromarray(rgb[..., 0], "L")
    if mode == "RGB":
        return Image.fromarray(rgb, "RGB")
    return Image.fromarray(np.dstack([rgb, np.where(light, 255, see_through).astype(np.uint8)]), "RGBA")


# ---------------------------------------------------------------- the measure


def test_ciede2000_gives_the_published_numbers():
    """Pairs of Sharma, Wu and Dalal (2005), table 1: also the ones where hues are opposite."""
    pairs = np.array([
        [50, 2.6772, -79.7751, 50, 0, -82.7485, 2.0425], [50, -1.3802, -84.2814, 50, 0, -82.7485, 1.0],
        [50, 0, 0, 50, -1, 2, 2.3669], [50, 2.49, -0.001, 50, -2.49, 0.0009, 7.1792],
        [50, 2.49, -0.001, 50, -2.49, 0.0011, 7.2195], [50, 2.5, 0, 73, 25, -18, 27.1492],
        [60.2574, -34.0099, 36.2677, 60.4626, -34.1751, 39.4387, 1.2644],
        [22.7233, 20.0904, -46.6940, 23.0331, 14.9730, -42.5619, 2.0373],
        [90.8027, -2.0831, 1.4410, 91.1528, -1.6435, 0.0447, 1.4441], [2.0776, 0.0795, -1.1350, 0.9033, -0.0636, -0.5514, 0.9082],
    ])  # fmt: skip
    assert light_check.ciede2000(pairs[:, :3], pairs[:, 3:6]) == pytest.approx(pairs[:, 6], abs=1e-4)


def test_the_same_model_differs_by_nothing_and_a_yellow_one_by_a_lot():
    brown = scene(painted(checkered("RGB", BROWN)))
    same = light_check.compare(brown, scene(painted(checkered("RGB", BROWN))))
    assert same.ok and same.mean < 0.2
    yellow = light_check.compare(brown, scene(painted(checkered("RGB", (250, 250, 40)))))
    assert not yellow.ok and yellow.mean > 20


def test_one_wrong_cushion_is_noticed_although_the_mean_is_fine():
    """95 % of the surface has to be right, not only the average."""
    size = dict(at=(0, 0, 0))
    good = trimesh.Scene([part((2, 0.8, 0.9), colour=BROWN, **size), part((0.5, 0.5, 0.5), at=(2, 0, 0), colour=BROWN)])
    bad = trimesh.Scene([part((2, 0.8, 0.9), colour=BROWN, **size), part((0.5, 0.5, 0.5), at=(2, 0, 0), colour=(120, 100, 40))])
    found = light_check.compare(good, bad)
    assert found.mean < light_check.MEAN_LIMIT and found.p95 > light_check.MOST_LIMIT and not found.ok


# ---------------------------------------------------------------- the real tool


class TestRealTool:
    pytestmark = needs_node

    @pytest.mark.parametrize(("mode", "see_through", "alpha_mode"), [
        ("RGB", 255, "OPAQUE"),
        ("RGBA", 255, "OPAQUE"),  # what TRELLIS.2 writes: four channels, all solid
        ("RGBA", 60, "OPAQUE"),  # solid, yet the file carries see-through pixels: they mean nothing
        ("RGBA", 60, "BLEND"),
        ("RGBA", 0, "MASK"),
        ("L", 255, "OPAQUE"),
    ])  # fmt: skip
    @pytest.mark.parametrize("size", [1500, 3000])  # as it is, and made smaller
    def test_every_kind_of_texture_keeps_its_colours(self, mode, see_through, alpha_mode, size):
        source = painted(checkered(mode, BROWN, see_through, size), alpha_mode)
        light, info = webmodel.build(source)
        found = light_check.compare(scene(source), scene(light))
        if (mode, alpha_mode) == ("RGBA", "MASK"):  # under a hole there is no colour to keep: look at what can be seen
            seen = [s.visual.material.baseColorTexture for s in scene(light).geometry.values()][0].convert("RGBA")
            solid = np.asarray(seen).reshape(-1, 4)
            solid = solid[solid[:, 3] > 250][:, :3].mean(axis=0)
            assert np.abs(solid - BROWN).max() < 4
        else:
            assert found.ok, found
        assert info["version"] == webmodel.version() == webmodel.made_with(light)
        gltf, _ = mesh.read_glb(light)
        assert gltf["materials"][0].get("alphaMode", "OPAQUE") == alpha_mode

    def test_a_model_of_the_day_the_sofas_were_yellow_passes_now(self, client, A, W, make_product):
        product = make_product()
        asset = checked(upload(client, A, W, product, painted(checkered("RGBA", BROWN, 255, 2500))))
        assert outcomes(asset)["web_colour"] == "pass" and assets.light_is_current(asset)
        assert asset.metrics["web_colours"]["after"] == pytest.approx(asset.metrics["web_colours"]["before"], abs=2)
        shown = client.get(f"/api/assets/{asset.id}", headers=A).json()
        assert shown["web_is_current"] is True


# ---------------------------------------------------------------- what is not used


@pytest.fixture
def yellow_tool(monkeypatch):
    """The tool as it was: the right shape, the wrong colours."""
    good = webmodel.build
    state = {"yellow": True}

    def build(data: bytes):
        _, info = good(data)
        return (painted(checkered("RGB", (250, 250, 40))) if state["yellow"] else data), info

    monkeypatch.setattr(webmodel, "build", build)
    return state


def test_wrong_colours_are_the_tools_fault_and_the_file_is_not_used(client, A, W, make_product, yellow_tool):
    product = make_product()
    asset = checked(upload(client, A, W, product, painted(checkered("RGB", BROWN))))
    assert asset.status == "in_review"  # the model itself is not refused
    assert asset.web_path is None and not assets.light_is_current(asset)
    [check] = [c for c in asset.checks if c["code"] == "web_colour"]
    assert check["outcome"] == "fail" and not check["required"] and "fault of our tool" in check["message"]
    assert client.get(f"/api/assets/{asset.id}/web-file", headers=A).status_code == 404
    # the tool is put right: the same model gets its file without another check and without a GPU
    yellow_tool["yellow"] = False
    with Session(get_engine(), expire_on_commit=False) as s:
        again = s.get(Asset, asset.id)
        before = (again.fit_path, again.checked_at, len(again.checks))
        assert assets.remake_light(s, get_storage(), again) is True
        s.commit()
        assert (again.fit_path, again.checked_at) == before[:2] and again.status == "in_review"
        codes = [c["code"] for c in again.checks]
        assert len(codes) == len(set(codes)) and codes[-1] == "visual_review" and outcomes(again)["web_colour"] == "pass"


def test_a_workers_light_file_counts_only_with_todays_version(client, A, W, make_product):
    """Version 1 of the tool made yellow files: a worker that still has it sends one like that."""
    from helpers import claim, queue
    from test_protocol_v2 import WORKER2, complete, send

    model = painted(checkered("RGB", BROWN))
    for sent, expected in ((model, "dashboard"), (stamped(model, "1.0.0"), "dashboard"), (stamped(model), "worker"),
                           (stamped(painted(checkered("RGB", (250, 250, 40)))), "dashboard")):  # fmt: skip
        product = make_product()
        queue(client, A, product, candidates=1)
        job = claim(client, W, WORKER2)
        asset_id = send(client, W, job, 0, model, web=sent).json()["asset_id"]
        complete(client, W, job)
        assert checked(asset_id).metrics["web_made_by"] == expected


def test_the_command_makes_what_is_out_of_date_and_nothing_else(client, A, W, make_product, db, capsys):
    from sqlalchemy import text

    old, new = (checked(upload(client, A, W, make_product(), painted(checkered("RGB", BROWN)))) for _ in range(2))
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.assets SET web_version = NULL WHERE id = :i"), {"i": old.id})
    code, out = run(capsys, "remake-light")
    assert code == 2
    code, out = run(capsys, "remake-light", "--all", "--dry-run")
    assert code == 0 and "1 file(s)" in out and str(old.id)[:8] in out and str(new.id)[:8] not in out
    with Session(get_engine()) as s:
        assert s.get(Asset, old.id).web_version is None  # a dry run changes nothing
    code, out = run(capsys, "remake-light", "--all")
    assert code == 0 and "1 made, 0 not" in out
    assert "Nothing to do" in run(capsys, "remake-light", "--all")[1]
    code, out = run(capsys, "remake-light", str(new.id)[:8])  # one that is current can still be made again
    assert code == 0 and "1 made" in out
