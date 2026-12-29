"""Checking generated models: fitting to the real size (losslessly), the checks, and review."""

import io

import numpy as np
import pytest
import trimesh
from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import WORKER, claim, queue
from naqshkaar_dashboard import mesh
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset
from naqshkaar_dashboard.services import assets
from naqshkaar_dashboard.storage import get_storage


def box_glb(extents=(1.0, 0.6, 0.5), offset=(0.3, 0.2, -0.1)) -> bytes:
    """A box of the given size (x, y, z), off-centre and floating, like raw engine output."""
    box = trimesh.creation.box(extents=extents)
    box.apply_translation(offset)
    return trimesh.Scene(box).export(file_type="glb")


def bounds_of(data: bytes) -> np.ndarray:
    scene = trimesh.load(io.BytesIO(data), file_type="glb", force="scene")
    return np.asarray(scene.bounds)


# ---------------------------------------------------------------- pure fitting maths


def test_fitting_scales_floors_and_centres_without_touching_the_mesh_data():
    original = box_glb()
    gltf, binary = mesh.read_glb(original)
    lo, hi = bounds_of(original)
    plan = mesh.plan_fit(lo, hi, width=1.194, depth=0.711, height=0.711, yaw_deg=0)
    fitted = mesh.write_glb(mesh.wrap_scene(gltf, plan.matrix), binary)
    flo, fhi = bounds_of(fitted)
    assert np.allclose(fhi - flo, [1.194, 0.711, 0.711], atol=1e-6)  # real size
    assert abs(flo[1]) < 1e-9  # standing on the floor
    assert np.allclose([(flo[0] + fhi[0]) / 2, (flo[2] + fhi[2]) / 2], 0, atol=1e-9)  # centred
    new_gltf, new_binary = mesh.read_glb(fitted)
    assert new_binary == binary  # geometry and textures byte for byte
    for key in ("meshes", "accessors", "bufferViews", "materials"):
        assert new_gltf.get(key) == gltf.get(key)


def test_a_model_lying_the_wrong_way_round_is_turned_to_match_the_footprint():
    lo, hi = np.array([0, 0, 0.0]), np.array([0.5, 1, 2.0])  # long along z, product long along x
    assert mesh.auto_quarter_turn(0.5, 2.0, width=2.0, depth=0.5) == 90
    assert mesh.auto_quarter_turn(2.0, 0.5, width=2.0, depth=0.5) == 0
    assert mesh.auto_quarter_turn(1.0, 1.02, width=1.0, depth=1.0) == 0  # square: no evidence
    plan = mesh.plan_fit(lo, hi, width=2.0, depth=0.5, height=1.0, yaw_deg=90)
    assert plan.distortion == pytest.approx(1.0)


def test_distortion_measures_how_much_the_shape_has_to_be_stretched():
    plan = mesh.plan_fit(np.zeros(3), np.ones(3), width=2.0, depth=1.0, height=1.0, yaw_deg=0)
    assert plan.distortion == pytest.approx(2.0)


def test_tolerance_is_five_millimetres_or_one_percent():
    assert mesh.tolerance_m(0.2) == 0.005 and mesh.tolerance_m(2.0) == pytest.approx(0.02)


# ---------------------------------------------------------------- the check queue (database)


def upload(client, A, W, product, glb: bytes) -> str:
    queue(client, A, product)
    job = claim(client, W)
    response = client.post(f"/api/worker/jobs/{job['job_id']}/result", headers=W,
                           data={"worker_id": WORKER["worker_id"]}, files={"file": ("m.glb", glb)})
    assert response.status_code == 200, response.text
    return response.json()["asset_id"]


def checked(asset_id: str) -> Asset:
    assets.check_pending(get_engine(), get_storage())
    with Session(get_engine(), expire_on_commit=False) as s:
        return s.get(Asset, asset_id)


def outcomes(asset: Asset) -> dict[str, str]:
    return {c["code"]: c["outcome"] for c in asset.checks}


def test_a_good_model_is_fitted_to_the_product_and_waits_for_review(client, A, W, make_product):
    product = make_product(width=119.4, depth=71.1, height=71.1)
    asset = checked(upload(client, A, W, product, box_glb((1.0, 0.6, 0.6))))
    assert asset.status == "in_review", asset.checks
    o = outcomes(asset)
    assert all(o[k] == "pass" for k in ("file_readable", "extent_width", "extent_depth", "extent_height",
                                        "scale_distortion", "embedded_resources", "file_reloads"))  # fmt: skip
    assert o["visual_review"] == "pending"
    assert asset.fitted_extents_m == pytest.approx({"width": 1.194, "depth": 0.711, "height": 0.711})
    fitted = (get_settings().data_dir / asset.fit_path).read_bytes()
    assert np.allclose(np.ptp(bounds_of(fitted), axis=0), [1.194, 0.711, 0.711], atol=1e-6)
    detail = client.get(f"/api/jobs/{asset.job_id}", headers=A).json()
    assert detail["status"] == "succeeded"


def test_a_model_whose_shape_does_not_match_goes_to_review_and_says_what_the_app_will_do(client, A, W, make_product):
    product = make_product(width=200, depth=90, height=85)  # a long sofa ...
    asset = checked(upload(client, A, W, product, box_glb((0.5, 1.0, 0.5))))  # ... given a tall pole
    assert asset.status == "in_review" and outcomes(asset)["scale_distortion"] == "warn"
    [note] = [n for n in assets.notes(asset) if n["code"] == "scale_distortion"]
    assert assets.BOX_NOTE in note["message"]
    # the app compares the file's box with the listed size: its file must not hide the difference
    light = (get_settings().data_dir / asset.web_path).read_bytes()
    w, h, d = np.ptp(bounds_of(light), axis=0)
    assert w / h == pytest.approx(0.5) and h == pytest.approx(d * 2)  # its own proportions, evenly scaled
    fitted = (get_settings().data_dir / asset.fit_path).read_bytes()
    assert np.allclose(np.ptp(bounds_of(fitted), axis=0), [2.0, 0.85, 0.9], atol=1e-6)


def test_a_product_without_a_size_cannot_pass(client, A, W, make_product):
    asset = checked(upload(client, A, W, make_product(width=None, depth=None, height=None), box_glb()))
    assert asset.status == "needs_correction" and outcomes(asset)["dimensions_available"] == "fail"
    assert asset.fit_path  # still floored and centred, so the preview is usable


def test_an_estimated_size_is_flagged_but_does_not_block_review(client, A, W, make_product, db):
    product = make_product()
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET dimension_source = 'category_default' WHERE id = :i"),
                     {"i": product["id"]})  # fmt: skip
    asset = checked(upload(client, A, W, product, box_glb((1.0, 0.6, 0.6))))
    assert asset.status == "in_review" and outcomes(asset)["dimension_source"] == "warn"


def test_a_file_that_is_not_a_mesh_needs_correction(client, A, W, make_product):
    scene = trimesh.Scene()
    scene.add_geometry(trimesh.PointCloud(np.random.default_rng(1).random((20, 3))))
    asset = checked(upload(client, A, W, make_product(), scene.export(file_type="glb")))
    assert asset.status == "needs_correction"


def test_one_broken_model_does_not_stop_the_others(client, A, W, make_product, monkeypatch):
    first = upload(client, A, W, make_product(), box_glb((1.0, 0.6, 0.6)))
    second = upload(client, A, W, make_product(), box_glb((1.0, 0.6, 0.6)))
    real = assets.check_asset

    def flaky(db, storage, asset):
        if str(asset.id) == first:
            raise RuntimeError("disk on fire")
        return real(db, storage, asset)

    monkeypatch.setattr(assets, "check_asset", flaky)
    assert assets.check_pending(get_engine(), get_storage()) == 2
    with Session(get_engine()) as s:
        assert s.get(Asset, first).status == "needs_correction" and "disk on fire" in s.get(Asset, first).check_error
        assert s.get(Asset, second).status == "in_review"
