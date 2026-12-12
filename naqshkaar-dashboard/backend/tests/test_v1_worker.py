"""Compatibility: the UNMODIFIED v1 generator worker, with its real mock engine, runs a job against
this dashboard in-process. If this passes, your TRELLIS.2 worker speaks the same protocol."""

import pytest
from fastapi.testclient import TestClient

from helpers import queue

pytest.importorskip("trimesh", reason="the v1 generator's mock engine needs trimesh")
generator = pytest.importorskip(
    "naqshkaar_generator", reason="install ../../naqshkaar-catalogue-studio/generator"
)

from naqshkaar_generator.config import WorkerConfig  # noqa: E402
from naqshkaar_generator.worker import Worker  # noqa: E402


def test_the_unmodified_v1_worker_completes_a_job_end_to_end(
    app, client, A, worker_key, make_product, tmp_path
):
    product = make_product(pictures=("front.jpg", "alpha-side.png"))
    job = queue(client, A, product, engine="mock", n=2, params={"delay_seconds": 0})

    cfg = WorkerConfig(
        studio_url="http://testserver", api_key=worker_key, worker_id="v1-worker",
        engines=["mock"], work_dir=tmp_path / "work", poll_seconds=0.01,
        heartbeat_seconds=0.05, gpu_lock_file=None,
    )  # fmt: skip
    worker = Worker(cfg)
    # Route the worker's own HTTP client into the app (TestClient is an httpx.Client).
    worker.client.http = TestClient(app, headers=dict(worker.client.http.headers))
    worker.serve(
        once=True
    )  # hello -> claim -> download -> generate -> upload -> claim (empty) -> exit

    detail = client.get(f"/api/jobs/{job['id']}", headers=A).json()
    assert detail["status"] == "uploaded", detail["log"]
    assert detail["asset_id"] and detail["worker_id"] == "v1-worker"
    assert "[worker v1-worker] starting mock" in detail["log"]
    assert detail["runtime_meta"]["seconds"] >= 0
    [registered] = client.get("/api/workers", headers=A).json()
    assert registered["id"] == "v1-worker" and registered["engines"] == ["mock"]
