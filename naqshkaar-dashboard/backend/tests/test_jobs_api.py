"""Creating, listing, cancelling and re-running jobs (admin API)."""

from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from helpers import claim, queue
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import GenerationJob


def job_count(db) -> int:
    with Session(db) as s:
        return s.scalar(select(func.count()).select_from(GenerationJob))


def test_a_job_copies_its_pictures_as_png_and_snapshots_the_size(client, A, make_product):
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
    assert [i["role"] for i in job["inputs"]] == ["primary", "gallery"]
    assert all((i["width_px"], i["height_px"]) == (64, 48) for i in job["inputs"])
    stored = list((Path(get_settings().data_dir) / "inputs").glob("*.png"))
    assert len(stored) == 1  # both fake pictures are identical, so one content-addressed file
    assert stored[0].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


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
    assert response.status_code == 502 and "HTTP 404" in response.json()["detail"]
    assert job_count(db) == 0


def test_a_store_page_that_is_not_a_picture_is_refused(client, A, make_product):
    product = make_product(pictures=("text.jpg",))
    response = client.post(
        "/api/jobs", headers=A,
        json={"product_id": product["id"], "engine": "mock", "image_ids": product["image_ids"]},
    )  # fmt: skip
    assert response.status_code == 502 and "not a usable image" in response.json()["detail"]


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
