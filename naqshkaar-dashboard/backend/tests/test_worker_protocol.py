"""The worker protocol, step by step, as the v1 generator package speaks it."""

from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import WORKER, claim, make_glb, queue, raw_photo_job
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import GenerationJob
from naqshkaar_dashboard.services import jobs


def test_hello_registers_the_worker_and_its_gpu(client, A, W):
    body = client.post("/api/worker/hello", headers=W, json=WORKER).json()
    assert body == {"worker_id": "gpu-1", "poll_seconds": 5, "job_stale_minutes": 20}
    [worker] = client.get("/api/workers", headers=A).json()
    assert (worker["gpu_name"], worker["gpu_vram_gb"], worker["online"]) == ("RTX 4090", 24.0, True)
    engines = {e["code"]: e["online_workers"] for e in client.get("/api/engines", headers=A).json()}
    assert engines == {"trellis2": 1, "trellis": 0, "mock": 1}


def test_an_empty_queue_answers_204(client, W):
    assert claim(client, W) is None


def test_the_claimed_job_has_exactly_the_shape_the_worker_reads(client, A, W, make_product):
    product = make_product(width=119.4, depth=71.1, height=71.1)
    job = {"id": raw_photo_job(product, n=2)}  # one that was queued before 2026-12-29
    with Session(get_engine()) as s:
        jobs._snapshot_dimensions(s.get(GenerationJob, job["id"]), jobs.get_product(s, product["id"]))
        s.commit()
    payload = claim(client, W)
    assert set(payload) == {"job_id", "engine", "params", "attempt", "inputs", "product",
                            "target_dimensions_m"}  # fmt: skip
    assert (payload["job_id"], payload["engine"], payload["attempt"]) == (job["id"], "mock", 1)
    assert payload["target_dimensions_m"] == {"width": 1.194, "depth": 0.711, "height": 0.711}
    assert payload["product"] == {
        "product_id": product["id"],
        "name": "Billy 2 Seater Sofa",
        "category": "sofa",
        "placement_type": "floor",
    }
    assert [(i["position"], i["role"]) for i in payload["inputs"]] == [
        (0, "primary"),
        (1, "gallery"),
    ]
    assert (
        payload["inputs"][0]["url"] == f"/api/worker/jobs/{job['id']}/inputs/0"
    )  # relative, like v1


def test_a_product_without_dimensions_gets_null_target_dimensions(client, A, W, make_product):
    queue(client, A, make_product(width=None, depth=None, height=None))
    assert claim(client, W)["target_dimensions_m"] is None


def test_the_worker_downloads_its_inputs_as_png_only_while_it_holds_the_job(
    client, A, W, make_product
):
    job = queue(client, A, make_product())
    url = f"/api/worker/jobs/{job['id']}/inputs/0"
    assert client.get(url, headers=W).status_code == 404  # still queued
    claim(client, W)
    response = client.get(url, headers=W)
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    stored = next((Path(get_settings().data_dir) / "cutouts").glob("*.png")).read_bytes()
    assert response.content == stored
    assert client.get(f"/api/worker/jobs/{job['id']}/inputs/5", headers=W).status_code == 404
    assert client.get(url).status_code == 401


def test_only_matching_engines_are_claimed_in_priority_then_age_order(client, A, W, make_product):
    p = make_product()
    old = queue(client, A, p)
    queue(client, A, p, engine="trellis")
    urgent = queue(client, A, p, priority=5)
    worker = {**WORKER, "engines": ["mock"]}
    assert claim(client, W, worker)["job_id"] == urgent["id"]
    assert claim(client, W, worker)["job_id"] == old["id"]
    assert claim(client, W, worker) is None  # the trellis job waits for a worker that runs trellis


def test_progress_starts_the_job_and_keeps_a_busy_worker_online(client, A, W, make_product, db):
    job = queue(client, A, make_product())
    claim(client, W)
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.workers SET last_seen_at = now() - interval '1 hour'"))
    response = client.post(
        f"/api/worker/jobs/{job['id']}/progress",
        headers=W,
        json={"worker_id": "gpu-1", "progress": 42, "log": "loading weights"},
    )
    assert response.json() == {"status": "running", "cancel": False}
    detail = client.get(f"/api/jobs/{job['id']}", headers=A).json()
    assert (detail["status"], detail["progress"]) == ("running", 42.0)
    assert "loading weights" in detail["log"] and detail["started_at"]
    assert client.get("/api/workers", headers=A).json()[0]["online"] is True


def test_cancelling_a_running_job_tells_the_worker_to_stop(client, A, W, make_product):
    job = queue(client, A, make_product())
    claim(client, W)
    client.post(f"/api/jobs/{job['id']}/cancel", headers=A)
    response = client.post(
        f"/api/worker/jobs/{job['id']}/progress",
        headers=W,
        json={"worker_id": "gpu-1", "progress": 50},
    )
    assert response.json() == {"status": "cancelled", "cancel": True}


def test_a_worker_cannot_report_on_a_job_it_does_not_hold(client, A, W, make_product):
    job = queue(client, A, make_product())
    claim(client, W)
    response = client.post(
        f"/api/worker/jobs/{job['id']}/progress",
        headers=W,
        json={"worker_id": "somebody-else", "progress": 50},
    )
    assert response.status_code == 404


def test_an_uploaded_glb_becomes_an_asset_and_the_job_is_done(client, A, W, make_product):
    job = queue(client, A, make_product())
    claim(client, W)
    glb = make_glb()
    response = client.post(f"/api/worker/jobs/{job['id']}/result", headers=W,
                           data={"worker_id": "gpu-1", "meta": '{"seconds": 12.5, "peak_vram_gb": 18.2}'},
                           files={"file": ("out.glb", glb, "model/gltf-binary")})  # fmt: skip
    assert response.status_code == 200, response.text
    asset_id = response.json()["asset_id"]
    assert response.json()["status"] == "uploaded"
    stored = Path(get_settings().data_dir) / "assets" / f"{asset_id}.glb"
    assert stored.read_bytes() == glb
    detail = client.get(f"/api/jobs/{job['id']}", headers=A).json()
    assert (detail["status"], detail["progress"], detail["asset_id"]) == (
        "uploaded",
        100.0,
        asset_id,
    )
    assert (
        detail["runtime_meta"] == {"seconds": 12.5, "peak_vram_gb": 18.2} and detail["finished_at"]
    )
    again = client.post(
        f"/api/worker/jobs/{job['id']}/result",
        headers=W,
        data={"worker_id": "gpu-1"},
        files={"file": ("out.glb", glb)},
    )
    assert again.status_code == 409


def test_a_broken_upload_is_refused_and_the_job_goes_back_in_the_queue(client, A, W, make_product):
    job = queue(client, A, make_product())
    claim(client, W)
    response = client.post(
        f"/api/worker/jobs/{job['id']}/result",
        headers=W,
        data={"worker_id": "gpu-1"},
        files={"file": ("out.glb", make_glb()[:-8])},
    )
    assert response.status_code == 422 and "cut short" in response.json()["detail"]
    detail = client.get(f"/api/jobs/{job['id']}", headers=A).json()
    assert (detail["status"], detail["worker_id"], detail["asset_id"]) == ("queued", None, None)
    assert "invalid GLB" in detail["error_message"]


def test_an_oversized_upload_is_refused(client, A, W, make_product, monkeypatch):
    job = queue(client, A, make_product())
    claim(client, W)
    monkeypatch.setattr(get_settings(), "max_mesh_upload_mb", 0)
    response = client.post(
        f"/api/worker/jobs/{job['id']}/result",
        headers=W,
        data={"worker_id": "gpu-1"},
        files={"file": ("out.glb", make_glb())},
    )
    assert response.status_code == 413


def test_a_retryable_failure_requeues_until_the_attempts_run_out(client, A, W, make_product):
    job = queue(client, A, make_product())
    fail = {"worker_id": "gpu-1", "error": "CUDA out of memory", "retryable": True}
    claim(client, W)
    assert client.post(f"/api/worker/jobs/{job['id']}/fail", headers=W, json=fail).json() == {
        "status": "queued"
    }
    assert claim(client, W)["attempt"] == 2
    assert client.post(f"/api/worker/jobs/{job['id']}/fail", headers=W, json=fail).json() == {
        "status": "failed"
    }
    detail = client.get(f"/api/jobs/{job['id']}", headers=A).json()
    assert detail["error_message"] == "CUDA out of memory" and detail["finished_at"]
    assert claim(client, W) is None


def test_a_non_retryable_failure_fails_at_once(client, A, W, make_product):
    job = queue(client, A, make_product())
    claim(client, W)
    response = client.post(
        f"/api/worker/jobs/{job['id']}/fail",
        headers=W,
        json={"worker_id": "gpu-1", "error": "bad input", "retryable": False},
    )
    assert response.json() == {"status": "failed"}


def test_a_late_failure_report_does_not_undo_a_cancellation(client, A, W, make_product):
    job = queue(client, A, make_product())
    claim(client, W)
    client.post(f"/api/jobs/{job['id']}/cancel", headers=A)
    response = client.post(
        f"/api/worker/jobs/{job['id']}/fail",
        headers=W,
        json={"worker_id": "gpu-1", "error": "interrupted"},
    )
    assert response.json() == {"status": "cancelled"}
    assert "interrupted" in client.get(f"/api/jobs/{job['id']}", headers=A).json()["log"]
