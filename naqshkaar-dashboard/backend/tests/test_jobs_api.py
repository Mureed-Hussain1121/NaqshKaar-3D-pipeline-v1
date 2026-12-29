"""Creating, listing, cancelling and re-running jobs (admin API)."""

from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from helpers import claim, do_task, queue, raw_photo_job
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import GenerationJob


def job_count(db) -> int:
    with Session(db) as s:
        return s.scalar(select(func.count()).select_from(GenerationJob))


def test_a_job_gets_cut_outs_and_snapshots_the_size(client, A, make_product):
    product = make_product(width=119.4, depth=71.1, height=71.1)
    job = queue(client, A, product, engine="mock", n=2, params={"seed": 7})
    assert job["status"] == "queued" and job["attempts"] == 0 and job["max_attempts"] == 2
    assert job["target_dimensions_cm"] == {
        "width": 119.4,
        "depth": 71.1,
        "height": 71.1,
        "source": "scraped_spec",
    }
    assert job["params"] == {"delay_seconds": 3, "seed": 7}  # engine defaults + overrides
    assert [i["role"] for i in job["inputs"]] == ["cutout", "cutout"] and job["protocol"] == 2
    stored = list((Path(get_settings().data_dir) / "cutouts").glob("*.png"))
    assert len(stored) == 1  # both fake pictures are identical, so one content-addressed file
    data = stored[0].read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[25] == 6  # colour with transparency


def test_a_plain_photo_is_cut_out_first_and_that_is_said(client, A, make_product, db):
    product = make_product(pictures=("front.jpg",))
    body = {"product_id": product["id"], "engine": "trellis2", "image_ids": product["image_ids"]}
    answer = client.post("/api/jobs", headers=A, json=body).json()
    assert answer["job_id"] is None and "Removing the background, about 35 seconds" in answer["message"]
    again = client.post("/api/jobs", headers=A, json=body).json()
    assert again["task_id"] == answer["task_id"]  # pressed twice: one task
    assert job_count(db) == 0
    done = do_task(client, A, answer["task_id"])
    job = client.get(f"/api/jobs/{done['result']['job_id']}", headers=A).json()
    assert job["inputs"][0]["role"] == "cutout" and job_count(db) == 1
    straight = client.post("/api/jobs", headers=A, json=body).json()  # its cut-out is there now
    assert straight["job_id"] and straight["task_id"] is None


def test_a_transparent_picture_is_used_as_it_is(client, A, make_product, store):
    from conftest import QuickRemover

    product, before = make_product(pictures=("alpha.png",)), QuickRemover.calls
    job = queue(client, A, product)
    assert job["inputs"][0]["role"] == "cutout" and QuickRemover.calls == before


def test_trying_again_a_job_made_from_a_raw_photo_makes_one_from_the_cut_out(client, A, make_product):
    product = make_product()
    old = raw_photo_job(product, engine="trellis2", status="failed", params={"texture_size": 1024})
    assert client.get(f"/api/jobs/{old}", headers=A).json()["from_a_raw_photo"] is True
    answer = client.post(f"/api/jobs/{old}/retry", headers=A)
    assert answer.status_code == 201
    done = do_task(client, A, answer.json()["task_id"])
    job = client.get(f"/api/jobs/{done['result']['job_id']}", headers=A).json()
    assert (job["protocol"], job["engine"], job["inputs"][0]["role"]) == (2, "trellis2", "cutout")
    assert job["params"]["texture_size"] == 1024 and not job["from_a_raw_photo"]
    # that one is of the new kind: again at once
    client.post(f"/api/jobs/{job['id']}/cancel", headers=A)
    assert client.post(f"/api/jobs/{job['id']}/retry", headers=A).json()["job_id"]


def test_when_memory_is_short_the_task_waits_says_so_and_can_be_cancelled(client, A, make_product, monkeypatch, db):
    from naqshkaar_dashboard import machine
    from naqshkaar_dashboard.db import get_engine
    from naqshkaar_dashboard.services import tasks
    from naqshkaar_dashboard.storage import get_storage

    monkeypatch.setattr(machine, "short_of", lambda *a, **k: "Waiting for free memory: 0.4 GB is free, about 2.5 GB is needed.")
    product, said = make_product(pictures=("front.jpg",)), []
    task_id = client.post("/api/jobs", headers=A, json={
        "product_id": product["id"], "engine": "mock", "image_ids": product["image_ids"]}).json()["task_id"]  # fmt: skip

    def sleep(_seconds):
        said.append(client.get(f"/api/tasks/{task_id}", headers=A).json()["message"])
        if len(said) == 2:
            assert client.post(f"/api/tasks/{task_id}/cancel", headers=A).status_code == 200

    tasks.run_next(get_engine(), get_storage(), sleep=sleep)
    assert "0.4 GB is free" in said[0]
    assert client.get(f"/api/tasks/{task_id}", headers=A).json()["status"] == "cancelled" and job_count(db) == 0
    # with memory again it goes on where it was: the picture is not fetched twice
    monkeypatch.setattr(machine, "short_of", lambda *a, **k: None)
    client.post(f"/api/tasks/{task_id}/again", headers=A)
    do_task(client, A, task_id)
    assert job_count(db) == 1


def test_trellis2_takes_one_picture_and_more_is_refused_not_trimmed(client, A, make_product, db):
    product = make_product()
    response = client.post(
        "/api/jobs", headers=A,
        json={"product_id": product["id"], "engine": "trellis2", "image_ids": product["image_ids"][:3]},
    )  # fmt: skip
    assert response.status_code == 422
    assert "at most 1 picture" in response.json()["detail"]
    assert "ignored silently" in response.json()["detail"]
    assert job_count(db) == 0
    assert queue(client, A, product, engine="trellis2", n=1)["engine"] == "trellis2"


def test_trellis_takes_up_to_four_pictures(client, A, make_product):
    product = make_product(pictures=("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"))
    assert len(queue(client, A, product, engine="trellis", n=4)["inputs"]) == 4
    response = client.post(
        "/api/jobs", headers=A,
        json={"product_id": product["id"], "engine": "trellis", "image_ids": product["image_ids"]},
    )  # fmt: skip
    assert response.status_code == 422 and "at most 4" in response.json()["detail"]


def test_requests_that_make_no_sense_are_refused_and_create_nothing(client, A, make_product, db):
    mine, other = make_product(), make_product(title="Other")
    gone = make_product(active=False)
    cases = [
        ({"product_id": 999999, "engine": "mock", "image_ids": [1]}, 404, "No product"),
        ({"product_id": gone["id"], "engine": "mock", "image_ids": gone["image_ids"][:1]}, 409, "inactive"),
        ({"product_id": mine["id"], "engine": "nope", "image_ids": mine["image_ids"][:1]}, 422, "not available"),
        ({"product_id": mine["id"], "engine": "mock", "image_ids": other["image_ids"][:1]}, 422, "does not belong"),
        ({"product_id": mine["id"], "engine": "mock", "image_ids": [mine["image_ids"][0]] * 2}, 422, "twice"),
    ]  # fmt: skip
    for body, status, words in cases:
        response = client.post("/api/jobs", headers=A, json=body)
        assert response.status_code == status, (body, response.text)
        assert words in response.json()["detail"]
    assert (
        client.post("/api/jobs", headers=A, json={**cases[0][0], "image_ids": []}).status_code
        == 422
    )
    assert job_count(db) == 0


def test_a_disabled_engine_cannot_be_used(client, A, make_product, db):
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.engines SET is_enabled = false WHERE code = 'mock'"))
    product = make_product()
    response = client.post(
        "/api/jobs", headers=A,
        json={"product_id": product["id"], "engine": "mock", "image_ids": product["image_ids"][:1]},
    )  # fmt: skip
    assert response.status_code == 422


def test_a_picture_the_store_no_longer_serves_creates_no_job(client, A, make_product, db):
    product = make_product(pictures=("front.jpg", "missing.jpg"))
    response = client.post(
        "/api/jobs", headers=A,
        json={"product_id": product["id"], "engine": "mock", "image_ids": product["image_ids"]},
    )  # fmt: skip
    assert "HTTP 404" in do_task(client, A, response.json()["task_id"], status="failed")["error"]
    assert job_count(db) == 0


def test_a_store_page_that_is_not_a_picture_is_refused(client, A, make_product):
    product = make_product(pictures=("text.jpg",))
    response = client.post(
        "/api/jobs", headers=A,
        json={"product_id": product["id"], "engine": "mock", "image_ids": product["image_ids"]},
    )  # fmt: skip
    assert "cannot be used" in do_task(client, A, response.json()["task_id"], status="failed")["error"]


def test_a_queued_job_can_be_cancelled_once(client, A, W, make_product):
    job = queue(client, A, make_product())
    response = client.post(f"/api/jobs/{job['id']}/cancel", headers=A)
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    assert client.post(f"/api/jobs/{job['id']}/cancel", headers=A).status_code == 409
    assert claim(client, W) is None  # a cancelled job is never handed out


def test_a_rerun_is_a_new_job_with_the_same_pictures_and_the_current_size(
    client, A, make_product, db
):
    product = make_product(width=100)
    first = queue(client, A, product, n=2)
    client.post(f"/api/jobs/{first['id']}/cancel", headers=A)
    with db.begin() as conn:
        conn.execute(
            text("UPDATE public.products SET width_cm = 120 WHERE id = :i"), {"i": product["id"]}
        )
    response = client.post(f"/api/jobs/{first['id']}/retry", headers=A)
    assert response.status_code == 201
    again = response.json()
    assert again["id"] != first["id"] and again["status"] == "queued"
    assert [i["source_url"] for i in again["inputs"]] == [i["source_url"] for i in first["inputs"]]
    assert again["target_dimensions_cm"]["width"] == 120.0


def test_only_a_finished_job_can_be_rerun(client, A, make_product):
    job = queue(client, A, make_product())
    response = client.post(f"/api/jobs/{job['id']}/retry", headers=A)
    assert response.status_code == 409 and "queued" in response.json()["detail"]


def test_jobs_are_listed_newest_first_and_can_be_filtered(client, A, make_product):
    p1, p2 = make_product(), make_product()
    a = queue(client, A, p1)
    b = queue(client, A, p2)
    client.post(f"/api/jobs/{a['id']}/cancel", headers=A)
    everything = client.get("/api/jobs", headers=A).json()
    assert everything["total"] == 2 and [j["id"] for j in everything["items"]] == [b["id"], a["id"]]
    assert [j["id"] for j in client.get("/api/jobs?status=queued", headers=A).json()["items"]] == [
        b["id"]
    ]
    assert client.get(f"/api/jobs?product_id={p1['id']}", headers=A).json()["total"] == 1
    assert client.get("/api/jobs?status=bogus", headers=A).status_code == 422
    assert (
        client.get(f"/api/jobs/{a['id']}", headers=A).json()["log"].startswith("[dashboard] queued")
    )
    assert (
        client.get("/api/jobs/00000000-0000-0000-0000-000000000000", headers=A).status_code == 404
    )
