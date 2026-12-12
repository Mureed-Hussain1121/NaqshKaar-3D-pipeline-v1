"""The queue under pressure: concurrent claims, and workers that go silent."""

import threading

from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import claim, queue
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.main import sweep_stale_jobs
from naqshkaar_dashboard.services import jobs


def test_concurrent_claims_never_hand_out_the_same_job(client, A, make_product):
    product = make_product()
    created = {queue(client, A, product)["id"] for _ in range(5)}
    start = threading.Barrier(8)
    claimed: list[str | None] = []
    lock = threading.Lock()

    def worker(n: int) -> None:
        with Session(get_engine()) as s:
            # what POST /api/worker/claim does: register the worker, then claim, in one transaction
            jobs.register_worker(s, {"worker_id": f"w{n}", "engines": ["mock"]}, None)
            start.wait()
            job = jobs.claim_next_job(s, f"w{n}", ["mock"])
            s.commit()
            with lock:
                claimed.append(str(job.id) if job else None)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    taken = [c for c in claimed if c]
    assert len(claimed) == 8 and len(taken) == 5
    assert set(taken) == created  # every job exactly once


def _age_heartbeat(db, job_id: str, minutes: int) -> None:
    with db.begin() as conn:
        conn.execute(
            text("UPDATE studio.generation_jobs SET heartbeat_at = now() - make_interval(mins => :m) "
                 "WHERE id = :i"),
            {"m": minutes, "i": job_id},
        )  # fmt: skip


def test_a_silent_worker_loses_its_job_which_runs_again_then_fails_for_good(
    client, A, W, make_product, db
):
    """The sweep is the code whose FOR UPDATE crashed the v1 studio's worker on every poll."""
    job = queue(client, A, make_product())
    claim(client, W)
    _age_heartbeat(db, job["id"], 21)
    assert sweep_stale_jobs() == 1
    detail = client.get(f"/api/jobs/{job['id']}", headers=A).json()
    assert (detail["status"], detail["worker_id"], detail["attempts"]) == ("queued", None, 1)
    assert "no heartbeat from gpu-1 for 20 min" in detail["error_message"]

    claim(client, W)
    _age_heartbeat(db, job["id"], 21)
    assert sweep_stale_jobs() == 1
    assert client.get(f"/api/jobs/{job['id']}", headers=A).json()["status"] == "failed"


def test_a_worker_with_a_recent_heartbeat_keeps_its_job(client, A, W, make_product, db):
    job = queue(client, A, make_product())
    claim(client, W)
    _age_heartbeat(db, job["id"], 19)
    assert sweep_stale_jobs() == 0
    assert client.get(f"/api/jobs/{job['id']}", headers=A).json()["status"] == "claimed"


def test_the_sweep_runs_with_a_job_locked_by_another_session(client, A, W, make_product, db):
    """SKIP LOCKED: a job another session is busy with is left alone, not waited for."""
    job = queue(client, A, make_product())
    claim(client, W)
    _age_heartbeat(db, job["id"], 21)
    with db.connect() as other:
        other.execute(
            text("SELECT 1 FROM studio.generation_jobs WHERE id = :i FOR UPDATE"), {"i": job["id"]}
        )
        assert sweep_stale_jobs() == 0
        other.rollback()
    assert sweep_stale_jobs() == 1
