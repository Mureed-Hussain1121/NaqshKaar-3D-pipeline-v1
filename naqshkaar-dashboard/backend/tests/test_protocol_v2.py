"""Protocol 2 and the flow around it: cut-outs to the worker, several candidates back, the next try when one does not fit."""

import pytest
import trimesh
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import WORKER, broken_glb, claim, stamped
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset, GenerationJob
from naqshkaar_dashboard.services import assets, flow, jobs, pictures
from naqshkaar_dashboard.storage import get_storage
from test_pictures import FakeRemover, shop  # noqa: F401 - a fixture
from test_quality import part

WORKER2 = {**WORKER, "protocol": 2}
GOOD = (1.194, 0.711, 0.711)


def box_glb(extents):
    """A box in the colour of the test photo, off-centre like raw engine output."""
    return trimesh.Scene(part(extents, at=(0.3, 0.2, -0.1))).export(file_type="glb")


def run(shop, product, remover=None, engine="mock", queue=True):  # noqa: F811
    return flow.run(get_engine(), get_storage(), shop, remover or FakeRemover(), [product["id"]],
                    engine_code=engine, queue=queue)  # fmt: skip


def step(product):
    with Session(get_engine()) as s:
        return flow.decide(flow.load(s, [product["id"]])[0])


def send(client, W, job, number, data, **extra):
    files = {"file": ("m.glb", data)} | ({"web": ("w.glb", extra.pop("web"))} if "web" in extra else {})
    return client.post(f"/api/worker/jobs/{job['job_id']}/candidates/{number}", headers=W,
                       data={"worker_id": "gpu-1", **extra}, files=files)  # fmt: skip


def complete(client, W, job):
    return client.post(f"/api/worker/jobs/{job['job_id']}/complete", headers=W, json={"worker_id": "gpu-1"})


def finish(client, W, *models):
    """The worker takes the waiting job and sends these models; they are checked and the next try is started."""
    job = claim(client, W, WORKER2)
    for number, extents in enumerate(models):
        data = extents if isinstance(extents, bytes) else box_glb(extents)
        assert send(client, W, job, number, data).status_code == 200
    assert complete(client, W, job).status_code == 200
    assets.check_pending(get_engine(), get_storage())
    flow.after_checks(get_engine(), get_storage())
    return job


# ---------------------------------------------------------------- the protocol


def test_the_worker_gets_the_cutout_the_size_the_category_and_the_material(client, W, db, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET material = 'Velvet', color = 'Red'"))
    assert run(shop, product).queued == 1
    assert client.post("/api/worker/hello", headers=W, json=WORKER2).json()["protocol"] == 2
    job = claim(client, W, WORKER2)
    assert (job["protocol"], job["candidates"], job["candidates_done"]) == (2, 2, [])
    assert job["product"]["category"] == "sofa" and job["product"]["material"] == "Velvet" and job["product"]["color"] == "Red"
    assert job["target_dimensions_m"] == {"width": 1.194, "depth": 0.711, "height": 0.711}
    assert job["limits"]["max_stretch"] == 1.15
    [item] = job["inputs"]
    assert item["role"] == "cutout"
    png = client.get(item["url"], headers=W).content
    assert png[25] == 6  # the PNG header says: colour with transparency


def test_each_candidate_is_stored_once_and_the_best_is_shown_first(client, A, W, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    run(shop, product)
    job = claim(client, W, WORKER2)
    worse, better = box_glb((1.25, 0.711, 0.711)), box_glb(GOOD)
    first = send(client, W, job, 0, worse, scores='{"engine_confidence": 0.9}', meta='{"seed": 1}').json()
    again = send(client, W, job, 0, worse).json()
    assert first["asset_id"] == again["asset_id"] and first["status"] == "running"
    assert send(client, W, job, 0, better).status_code == 409  # another file under the same number
    assert send(client, W, job, 2, better).status_code == 422  # only two were asked for
    assert send(client, W, job, 1, better, web=stamped(better)).status_code == 200
    assets.check_pending(get_engine(), get_storage())  # checked while the job is still open
    assert complete(client, W, job).json() == {"status": "succeeded", "candidates": 2}
    detail = client.get(f"/api/jobs/{job['job_id']}", headers=A).json()
    assert len(detail["asset_ids"]) == 2
    best = client.get(f"/api/assets/{detail['asset_id']}", headers=A).json()
    assert best["candidate"] == 1 and best["metrics"]["web_made_by"] == "worker"
    [item] = client.get("/api/review", headers=A).json()["items"]
    assert [c["candidate"] for c in item["candidates"]] == [1, 0]
    assert item["candidates"][1]["worker_scores"] == {"engine_confidence": 0.9}
    [listed] = client.get("/api/products", headers=A).json()["items"]
    assert listed["status_3d"] == "model_ready" and listed["latest_asset_id"] == best["id"]


def test_a_job_cannot_be_completed_without_a_candidate_and_keeps_what_arrived_before_a_crash(client, W, shop, make_product):  # noqa: F811
    run(shop, make_product(pictures=("plain.jpg",)))
    job = claim(client, W, WORKER2)
    assert complete(client, W, job).status_code == 409
    send(client, W, job, 0, box_glb(GOOD))
    client.post(f"/api/worker/jobs/{job['job_id']}/fail", headers=W, json={"worker_id": "gpu-1", "error": "power cut"})
    retaken = claim(client, W, WORKER2)
    assert retaken["job_id"] == job["job_id"] and retaken["candidates_done"] == [0]


def test_an_old_worker_can_take_a_new_job(client, W, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    run(shop, product)
    job = claim(client, W)
    answer = client.post(f"/api/worker/jobs/{job['job_id']}/result", headers=W, data={"worker_id": "gpu-1"},
                         files={"file": ("m.glb", box_glb(GOOD))})  # fmt: skip
    assert answer.status_code == 200
    assets.check_pending(get_engine(), get_storage())
    assert step(product).action == "Review it"


@pytest.mark.parametrize(("fault", "statuses", "code"), [
    (None, ["in_review", "in_review"], None),
    ("stretch", ["in_review", "in_review"], "scale_distortion"),
    ("wrong_shape_first", ["in_review", "in_review"], "scale_distortion"),
    ("metal", ["in_review", "in_review"], "metallic"),
    ("floating", ["in_review", "in_review"], "loose_pieces"),
    ("black", ["in_review", "in_review"], "colour_match"),
    ("fail_first", ["in_review"], None),
])  # fmt: skip
def test_the_real_worker_with_the_mock_engine_exercises_every_path(
    app, worker_key, shop, make_product, tmp_path, fault, statuses, code  # noqa: F811
):  # fmt: skip
    from naqshkaar_generator.config import WorkerConfig
    from naqshkaar_generator.worker import Worker

    product = make_product(pictures=("plain.jpg",))
    run(shop, product, queue=False)
    with Session(get_engine()) as s:
        jobs.create_picture_job(s, get_storage(), picture=pictures.chosen(s, product["id"]), engine_code="mock",
                                params={"delay_seconds": 0, "mock_fault": fault})  # fmt: skip
        s.commit()
    cfg = WorkerConfig(studio_url="http://testserver", api_key=worker_key, worker_id="v2", engines=["mock"],
                       work_dir=tmp_path, poll_seconds=0.01, heartbeat_seconds=5, gpu_lock_file=None)  # fmt: skip
    worker = Worker(cfg)
    worker.client.http = TestClient(app, headers=dict(worker.client.http.headers))
    worker.serve(once=True)
    assets.check_pending(get_engine(), get_storage())
    with Session(get_engine()) as s:
        job = s.query(GenerationJob).one()
        assert job.status == "succeeded", job.log
        found = sorted(job.assets, key=flow.candidate_order)
        assert [a.status for a in found] == statuses, [[c for c in a.checks if c["outcome"] != "pass"] for a in found]
        if code:
            outcome = {c["code"]: c["outcome"] for c in found[-1].checks}[code]
            assert outcome == "warn"  # a note for the person who reviews
        assert found[0].runtime_meta["worker_version"].startswith("2.")
        if fault is None:  # one unit across as it comes out, the listed size once fitted
            assert found[0].fitted_extents_m["width"] == pytest.approx(1.194, abs=0.001)


# ---------------------------------------------------------------- several pictures of one product


def test_one_picture_is_sent_unless_several_are_asked_for(shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain1.jpg", "plain2.jpg", "small.jpg"))
    run(shop, product, queue=False)
    with Session(get_engine()) as s:
        chosen = pictures.chosen(s, product["id"])
        alone = jobs.create_picture_job(s, get_storage(), picture=chosen, engine_code="mock")
        assert [i.role for i in alone.inputs] == ["cutout"]
        several = jobs.create_picture_job(s, get_storage(), picture=chosen, engine_code="mock",
                                          params={"several_pictures": "join"})  # fmt: skip
        sent = [i.source_url.rsplit("/", 1)[-1] for i in sorted(several.inputs, key=lambda i: i.position)]
        assert sent[0] == chosen.source_url.rsplit("/", 1)[-1] and sorted(sent) == ["plain1.jpg", "plain2.jpg"]


def test_several_pictures_need_a_second_good_cut_out(shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg", "small.jpg"))
    run(shop, product, queue=False)
    with Session(get_engine()) as s, pytest.raises(jobs.JobError, match="no other picture"):
        jobs.create_picture_job(s, get_storage(), picture=pictures.chosen(s, product["id"]), engine_code="mock",
                                params={"several_pictures": "join"})  # fmt: skip


# ---------------------------------------------------------------- stretch limits and the next try


def test_a_stretch_between_the_limits_needs_the_reviewer_to_compare_both_shapes(client, A, W, shop, make_product):  # noqa: F811
    product = make_product(width=100, depth=60, height=60, pictures=("plain.jpg",))
    run(shop, product)
    finish(client, W, (1.08, 0.6, 0.6), (1.10, 0.6, 0.6))
    [item] = client.get("/api/review", headers=A).json()["items"]
    exact, stretched = item["candidates"]
    assert not exact["needs_stretch_look"] and stretched["needs_stretch_look"]  # 1.08 itself still passes
    url = f"/api/assets/{stretched['id']}/review"
    refused = client.post(url, headers=A, json={"decision": "approve"})
    assert refused.status_code == 409 and "Compare both shapes" in refused.json()["detail"]
    assert client.post(url, headers=A, json={"decision": "approve", "stretch_ok": True, "front_ok": True, "notes_ok": True}).json()["status"] == "approved"
    with Session(get_engine()) as s:
        assert s.get(Asset, stretched["id"]).stretch_confirmed_by == "test admin"


def test_1_15_is_shown_by_the_app_and_more_is_said_to_be_a_box(client, W, shop, make_product):  # noqa: F811
    product = make_product(width=100, depth=60, height=60, pictures=("plain.jpg",))
    run(shop, product)
    finish(client, W, (1.15, 0.6, 0.6), (1.16, 0.6, 0.6))
    with Session(get_engine()) as s:
        first, second = s.query(Asset).order_by(Asset.candidate)
        assert first.status == second.status == "in_review"
        said = [next(c for c in a.checks if c["code"] == "scale_distortion") for a in (first, second)]
        assert [c["outcome"] for c in said] == ["warn", "warn"]
        assert assets.BOX_NOTE not in said[0]["message"] and assets.BOX_NOTE in said[1]["message"]


def test_a_broken_file_is_made_once_more_and_then_a_person_is_asked(client, W, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg", "plain2.jpg"))
    run(shop, product)
    first = finish(client, W, broken_glb())  # only one of its two candidates arrived
    with Session(get_engine()) as s:
        waiting = s.query(GenerationJob).filter_by(status="queued").one()
        assert waiting.picture_id == s.get(GenerationJob, first["job_id"]).picture_id and waiting.params["seed"] == 101
    finish(client, W, broken_glb(), broken_glb())
    now = step(product)
    assert now.who == "person" and "The file was broken (File opens)" in now.blocker
    assert run(shop, product).queued == 0 and flow.after_checks(get_engine(), get_storage()) == 0


def test_a_wrong_shape_asks_a_person_and_never_the_gpu_and_a_corrected_size_fits_it_again(client, W, db, shop, make_product):  # noqa: F811
    product = make_product(width=200, depth=90, height=85, pictures=("plain.jpg", "plain2.jpg"))
    run(shop, product)
    wrong = (0.5, 1.0, 0.5)
    finish(client, W, wrong, wrong)
    assert step(product).action == "Review it"
    assert run(shop, product).queued == 0
    with Session(get_engine()) as s:
        assert s.query(GenerationJob).count() == 1  # nothing was tried by itself
    # the size on the page was read wrongly: once corrected, the same models are fitted to the new size
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET width_cm = 50, depth_cm = 50, height_cm = 100"))
    assert run(shop, product).stale == 1
    assert step(product).action == "Review it"
    with Session(get_engine()) as s:
        assert all(a.distortion == pytest.approx(1.0, abs=0.01) for a in s.query(Asset))


# ---------------------------------------------------------------- the flow


def test_every_stage_is_shown_with_what_blocks_it_and_who_is_next(client, A, W, db, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    assert (step(product).stage, step(product).who) == ("size_ok", "dashboard")
    run(shop, product, engine="trellis2", queue=False)
    assert (step(product).stage, step(product).todo) == ("picture_ok", "queue")
    run(shop, product, engine="trellis2")
    waiting = step(product)
    assert (waiting.stage, waiting.who) == ("queued", "gpu") and "No worker" in waiting.blocker
    finish(client, W, GOOD, GOOD)
    assert (step(product).stage, step(product).action) == ("generated", "Review it")
    [item] = client.get("/api/review", headers=A).json()["items"]
    client.post(f"/api/assets/{item['candidates'][0]['id']}/review", headers=A,
                json={"decision": "approve", "front_ok": True, "notes_ok": True})
    assert (step(product).stage, step(product).action) == ("reviewed", "Publish it")
    body = client.get("/api/flow", headers=A).json()
    assert {s["code"]: s["here"] for s in body["stages"]}["reviewed"] == 1 and body["items"][0]["who"] == "person"


@pytest.mark.parametrize(("change", "stage", "who", "words"), [
    ("width_cm = NULL", "scraped", "person", "incomplete"),
    ("dimension_source = 'category_default'", "scraped", "person", "typical size"),
    ("dimension_confidence = 'low'", "scraped", "person", "not certain"),
    ("review_reasons = '{dimension_implausible:height}'", "scraped", "person", "cannot be right"),
    ("review_reasons = '{something_new}'", "scraped", "person", "something_new"),
    ("price = NULL", "scraped", "person", "No price"),
    ("in_stock = false", "scraped", "store", "Sold out"),
    ("review_reasons = '{missing_description}'", "size_ok", "dashboard", None),
])  # fmt: skip
def test_what_stops_a_product_before_any_work_is_spent_on_it(db, shop, make_product, change, stage, who, words):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    with db.begin() as conn:
        conn.execute(text(f"UPDATE public.products SET {change}"))
    now = step(product)
    assert (now.stage, now.who) == (stage, who) and (words is None or words in now.blocker)
    if who != "dashboard":
        done = run(shop, product)
        assert (done.pictures, done.cutouts, done.queued) == (0, 0, 0) and shop.calls == []


def test_running_again_repeats_nothing_and_loses_nothing(client, A, W, db, shop, make_product):  # noqa: F811
    product, remover = make_product(pictures=("plain.jpg", "small.jpg")), FakeRemover()
    first = run(shop, product, remover)
    assert (first.pictures, first.cutouts, first.queued) == (2, 2, 1)
    again = run(shop, product, remover)
    assert (again.pictures, again.cutouts, again.queued, again.problems) == (0, 0, 0, [])
    finish(client, W, GOOD, GOOD)
    [item] = client.get("/api/review", headers=A).json()["items"]
    client.post(f"/api/assets/{item['candidates'][0]['id']}/review", headers=A,
                json={"decision": "approve", "front_ok": True, "notes_ok": True})
    with db.begin() as conn:  # a new price and sold out: no new model
        conn.execute(text("UPDATE public.products SET price = 900, in_stock = true"))
    done = run(shop, product, remover)
    assert (done.queued, done.stale) == (0, 0) and step(product).stage == "reviewed"
    with db.begin() as conn:  # a new size: the approved model is stale, is fitted again and needs a new look
        conn.execute(text("UPDATE public.products SET width_cm = 122"))
    assert run(shop, product, remover).stale == 1
    assert step(product).action == "Review it"
    with Session(get_engine()) as s:
        assert s.query(GenerationJob).count() == 1 and s.query(Asset).count() == 2


def test_a_rejected_model_waits_for_a_person_and_regenerating_uses_a_new_seed(client, A, W, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    run(shop, product)
    finish(client, W, GOOD, GOOD)
    [item] = client.get("/api/review", headers=A).json()["items"]
    for c in item["candidates"]:
        answer = client.post(f"/api/assets/{c['id']}/review", headers=A,
                             json={"decision": "reject", "reason": "extra_things", "note": "the plant"})  # fmt: skip
        assert answer.json()["reject_reason"] == "extra_things"
    now = step(product)
    assert now.who == "person" and "extra" in now.blocker and "the plant" in now.blocker
    assert run(shop, product).queued == 0
    assert client.post(f"/api/assets/{item['candidates'][0]['id']}/review", headers=A,
                       json={"decision": "reject", "reason": "because"}).status_code in (409, 422)  # fmt: skip
    job = client.post(f"/api/products/{product['id']}/regenerate", headers=A, json={"engine": "mock"}).json()
    detail = client.get(f"/api/jobs/{job['job_id']}", headers=A).json()
    assert detail["params"]["seed"] == 201 and detail["status"] == "queued"


def test_a_rug_is_built_here_without_a_worker(client, A, db, shop, make_product):  # noqa: F811
    product = make_product(title="Rug", width=200, depth=150, height=1.2, pictures=("plain.jpg",))
    with db.begin() as conn:
        conn.execute(text("UPDATE public.categories SET slug = 'rug'"))
    done = run(shop, product)
    assert (done.built, done.queued, done.checked) == (1, 0, 1)
    [item] = client.get("/api/review", headers=A).json()["items"]
    [model] = item["candidates"]
    assert model["engine"] == "flat" and model["status"] == "in_review" and item["is_flat"]
    assert model["fitted_extents_m"] == pytest.approx({"width": 2.0, "depth": 1.5, "height": 0.012})
    corners = [[0.25, 0.3], [0.75, 0.3], [0.75, 0.8], [0.25, 0.8]]
    picture = item["pictures"][0]["id"]
    assert client.put(f"/api/pictures/{picture}/corners", headers=A, json={"corners": corners[::-1]}).status_code == 422
    assert client.put(f"/api/pictures/{picture}/corners", headers=A, json={"corners": corners}).json()["corners"] == corners
    assert client.post(f"/api/products/{product['id']}/regenerate", headers=A).json()["asset_id"]


def test_the_selection_is_a_list_and_nothing_else(client, A, make_product):
    one, two = make_product(title="One"), make_product(title="Two")
    assert len(client.get("/api/flow", headers=A).json()["items"]) == 2  # nothing selected: everything
    assert client.put("/api/flow/selection", headers=A, json={"product_ids": [two["id"]]}).json() == {"selected": 1}
    assert [i["title"] for i in client.get("/api/flow", headers=A).json()["items"]] == ["Two"]
    assert len(client.get("/api/flow?all=true", headers=A).json()["items"]) == 2
    assert client.put("/api/flow/selection", headers=A, json={"product_ids": [999]}).status_code == 404
    assert client.put("/api/flow/selection", headers=A, json={"product_ids": [one["id"], two["id"]]}).json()["selected"] == 2


def test_the_new_pages_need_an_admin(client, W):
    for path in ("/api/flow", "/api/review", "/api/pictures/1/cutout", "/api/products/1/pictures"):
        assert client.get(path).status_code == 401 and client.get(path, headers=W).status_code == 403
    assert get_settings().candidates == 2


def test_the_calibration_set_takes_each_kind_once_and_says_what_is_missing(db, shop, make_product):  # noqa: F811
    product = make_product(title="Red Velvet Sofa", pictures=("plain.jpg",))
    run(shop, product, queue=False)
    with Session(get_engine()) as s:
        found = {kind: product_id for kind, product_id, _ in flow.calibration(s)}
    assert len(found) == 8 and found["fabric sofa"] == product["id"]
    assert [k for k, v in found.items() if v] == ["fabric sofa"]
