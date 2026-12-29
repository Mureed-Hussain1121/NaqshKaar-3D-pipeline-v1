"""`gpu-test`: one change at a time, the same products, one sheet a step. The worker is played by the test."""

import json

import pytest
import trimesh
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from helpers import broken_glb, claim
from naqshkaar_dashboard import cli, seeds
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset, GenerationEngine, GenerationJob
from naqshkaar_dashboard.services import assets, flow, gpu_test
from naqshkaar_dashboard.storage import get_storage
from test_looks_like_photo import Exact
from test_pictures import shop  # noqa: F401 - a fixture
from test_protocol_v2 import WORKER2, complete, run, send
from test_quality import part

FITS = [((1.2, 1.0, 0.4), (0, 0.5, 0))]
UNLIKE = [((1.2, 0.3, 0.4), (0, 0.15, 0)), ((0.2, 0.7, 0.4), (0, 0.65, 0))]  # the same size, another shape
STAGES = [{"stage": "shape", "seconds": 40.0, "peak_ram_gb": 5.1, "least_free_ram_gb": 3.2, "peak_vram_gb": 11.5}]


@pytest.fixture
def ready(shop, make_product):  # noqa: F811
    """Two kinds of the calibration set have a product: a fabric sofa and an L-shaped one is missing."""
    made = []
    for title in ("Red Velvet Sofa", "Blue Linen Sofa"):
        product = make_product(title=title, width=120, depth=40, height=100, pictures=("plain.jpg",))
        run(shop, product, Exact(), queue=False)
        made.append(product)
    return made


def worker(client, W, shape):
    """Called instead of sleeping: takes the waiting job, sends one model, and the server checks it."""

    def once(_seconds):
        job = claim(client, W, WORKER2)
        assert job is not None, "nothing is queued, but the command still waits"
        model = shape if isinstance(shape, bytes) else trimesh.Scene([part(*p) for p in shape]).export(file_type="glb")
        meta = json.dumps({"seconds": 61, "stages": STAGES})
        assert send(client, W, job, 0, model, meta=meta).status_code == 200
        assert complete(client, W, job).status_code == 200
        assets.check_pending(get_engine(), get_storage())
        flow.after_checks(get_engine(), get_storage())

    return once


def test(step, **kw):
    return cli.gpu_test_cmd(step, kw.pop("keep", False), kw.pop("use", False), kw.pop("output", None), "mock", **kw)


test.__test__ = False


def params(step):
    with Session(get_engine()) as s:
        jobs = s.scalars(select(GenerationJob).order_by(GenerationJob.created_at)).all()
        return [j.params for j in jobs if j.params.get("gpu_test") == step]


@pytest.mark.photo
def test_a_day_on_the_gpu(client, W, ready, tmp_path, capsys):
    assert test("b") == 1 and "Step a comes first" in capsys.readouterr().err

    assert test("memory", sleep=worker(client, W, UNLIKE)) == 0
    said = capsys.readouterr().out
    assert "11.5" in said and "3.2 GB of main memory stayed free" in said
    [used] = params("a")  # one product only, with step a's settings
    assert used["pipeline_type"] == "1024_cascade" and used["rough_shapes"] == 1 and used["ss_steps"] is None

    sheet = tmp_path / "a.jpg"
    assert test("a", output=str(sheet), sleep=lambda s: pytest.fail("step a is done already: memory made it")) == 0
    assert Image.open(sheet).width == 14 + 2 * 374 + 330  # photo and model
    assert test("a", keep=True) == 0
    assert "kept" in capsys.readouterr().out

    sheet = tmp_path / "b.jpg"
    assert test("b", output=str(sheet), sleep=worker(client, W, FITS)) == 0
    said = capsys.readouterr().out
    assert "better on 1 of 1, worse on 0" in said
    assert Image.open(sheet).width == 14 + 3 * 374 + 330  # photo, step a, step b
    [used] = params("b")
    assert used["rough_shapes"] == 12 and used["ss_steps"] is None and used["seed"] == 1  # one change, the same seed
    assert test("b", output=str(sheet), sleep=lambda s: pytest.fail("nothing is made twice")) == 0

    # c is built on a AND b; it is no better, so d is built on a and b only
    test("b", keep=True)
    assert test("c", output=str(tmp_path / "c.jpg"), sleep=worker(client, W, UNLIKE)) == 0
    assert "Not better on most: do not keep it." in capsys.readouterr().out
    assert params("c")[0]["rough_shapes"] == 12 and params("c")[0]["tex_steps"] == 22
    assert test("d", output=str(tmp_path / "d.jpg"), sleep=worker(client, W, FITS)) == 0
    assert params("d")[0]["tex_steps"] is None and params("d")[0]["pipeline_type"] == "1536_cascade"

    # only one picture has a cut-out: e says so and goes on
    assert test("e", output=str(tmp_path / "e.jpg"), sleep=worker(client, W, FITS)) == 0
    assert "no other picture" in capsys.readouterr().out

    assert test(None, use=True) == 0
    with Session(get_engine()) as s:
        kept = s.get(GenerationEngine, "mock").default_params
    assert kept["rough_shapes"] == 12 and kept["pipeline_type"] == "1024_cascade" and "gpu_test" not in kept
    assert json.loads((get_settings().data_dir / "gpu-test.json").read_text())["kept"] == ["a", "b"]


def test_a_refused_test_model_starts_no_next_try(client, W, ready, capsys):
    assert test("memory", sleep=worker(client, W, broken_glb())) == 0
    with Session(get_engine()) as s:
        [asset] = s.scalars(select(Asset)).all()
        assert asset.status == "needs_correction"
        assert len(s.scalars(select(GenerationJob)).all()) == 1
        facts = flow.load(s, [asset.product_id])[0]
        assert facts.assets == [] and flow.decide(facts).todo == "queue"  # its own first try is still to come


def test_the_steps_change_one_thing_each():
    assert [len(change) for _, change in gpu_test.STEPS.values()] == [0, 1, 3, 1, 1]  # c: one number for three stages
    known = next(e for e in seeds.ENGINES if e["code"] == "trellis2")["default_params"]
    for _, change in gpu_test.STEPS.values():
        assert set(change) <= set(known)


def test_better_on_most_means_more_than_half():
    assert gpu_test.better_on_most(["better"] * 5 + ["worse"] * 3)
    assert not gpu_test.better_on_most(["better"] * 4 + ["same"] * 4)


def test_low_memory_is_said_before_the_real_test():
    low = gpu_test.Result("fabric sofa", 1, "x", Asset(), None, [{**STAGES[0], "least_free_ram_gb": 0.9}], 60)
    assert "Give Docker more" in gpu_test.memory_report(low)[-1]


@pytest.mark.photo
def test_one_photo_and_several_on_one_sheet(client, W, shop, make_product, tmp_path, capsys):  # noqa: F811
    one, two = (make_product(title=t, width=120, depth=40, height=100, pictures=p) for t, p in
                (("Red Velvet Sofa", ("plain.jpg",)), ("Blue Linen Sofa", ("plain.jpg", "plain2.jpg"))))  # fmt: skip
    for product in (one, two):
        run(shop, product, Exact(), queue=False)
    sheet = tmp_path / "several.jpg"
    assert cli.gpu_several_cmd(str(sheet), "mock", sleep=worker(client, W, FITS)) == 0
    said = capsys.readouterr().out
    assert "1 product(s), three models each" in said and "best view (route)" in said
    with Session(get_engine()) as s:
        jobs = s.scalars(select(GenerationJob).order_by(GenerationJob.created_at)).all()
        assert {(j.product_id, j.params["several_pictures"], len(j.inputs), j.params["seed"]) for j in jobs} == {
            (two["id"], None, 1, 1), (two["id"], "cycle", 2, 1), (two["id"], "route", 2, 1)} and len(jobs) == 3  # fmt: skip
        kept = s.get(GenerationEngine, "mock").default_params
    assert "several_pictures" not in kept  # nothing changes by itself
    assert Image.open(sheet).size == (14 + 4 * 374, 70 + 360 + 14 + 58)
    # asked again, nothing is made twice
    assert cli.gpu_several_cmd(str(sheet), "mock", sleep=lambda s: pytest.fail("nothing is waiting")) == 0


def test_without_a_second_photo_it_says_what_to_do(ready, capsys):
    assert cli.gpu_several_cmd(None, "mock") == 1 and "two photos" in capsys.readouterr().err
