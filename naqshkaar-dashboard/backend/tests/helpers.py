"""Small helpers shared by the tests."""

from __future__ import annotations

import json
import struct

WORKER = {"worker_id": "gpu-1", "engines": ["mock", "trellis2"], "hostname": "lab-pc",
          "gpu_name": "RTX 4090", "gpu_vram_gb": 24.0, "version": "1.0.0"}  # fmt: skip


def make_glb(scene: dict | None = None) -> bytes:
    payload = json.dumps(scene or {"asset": {"version": "2.0"}}).encode()
    payload += b" " * ((4 - len(payload) % 4) % 4)
    total = 12 + 8 + len(payload)
    return (
        struct.pack("<4sII", b"glTF", 2, total)
        + struct.pack("<I4s", len(payload), b"JSON")
        + payload
    )


def queue(client, admin_headers, product, *, engine="mock", n=1, **extra) -> dict:
    """Ask for a model, let the dashboard fetch and cut out the pictures, and return the job that came of it."""
    response = client.post(
        "/api/jobs",
        headers=admin_headers,
        json={"product_id": product["id"], "engine": engine,
              "image_ids": product["image_ids"][:n], **extra},
    )  # fmt: skip
    assert response.status_code == 201, response.text
    answer = response.json()
    if answer["task_id"]:
        answer = do_task(client, admin_headers, answer["task_id"])["result"]
    return client.get(f"/api/jobs/{answer['job_id']}", headers=admin_headers).json()


def do_task(client, admin_headers, task_id, status="done") -> dict:
    """Let the dashboard do its waiting work, as its runner does, and return this task."""
    from naqshkaar_dashboard.db import get_engine
    from naqshkaar_dashboard.services import tasks
    from naqshkaar_dashboard.storage import get_storage

    while tasks.run_next(get_engine(), get_storage(), sleep=lambda s: None) is not None:
        pass
    task = client.get(f"/api/tasks/{task_id}", headers=admin_headers).json()
    assert task["status"] == status, task
    return task


def broken_glb() -> bytes:
    """A file that opens and holds nothing a person could look at."""
    return make_glb({"asset": {"version": "2.0"}, "scenes": [{"nodes": []}], "scene": 0})


def raw_photo_job(product, *, engine="mock", n=1, status="queued", **more) -> str:
    """A job of the old kind (protocol 1), as the Generate page made them until 2026-12-29: the store's photos as they
    are. New ones are not made any more, but those in a database must still be served and can be tried again."""
    import hashlib

    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from conftest import picture
    from naqshkaar_dashboard import scraper
    from naqshkaar_dashboard.db import get_engine
    from naqshkaar_dashboard.models import GenerationJob, JobInput
    from naqshkaar_dashboard.storage import get_storage

    png = picture("PNG")
    digest = hashlib.sha256(png).hexdigest()
    get_storage().write(f"inputs/{digest}.png", png)
    with Session(get_engine()) as s:
        c = scraper.product_images.c
        rows = s.execute(select(c.id, c.source_url).where(c.id.in_(product["image_ids"][:n])).order_by(c.position)).all()
        job = GenerationJob(product_id=product["id"], engine_code=engine, status=status, **more)
        job.inputs = [
            JobInput(position=i, product_image_id=r.id, source_url=r.source_url, stored_path=f"inputs/{digest}.png",
                     sha256=digest, width_px=64, height_px=48, role="primary" if i == 0 else "gallery")
            for i, r in enumerate(rows)
        ]  # fmt: skip
        s.add(job)
        s.commit()
        return str(job.id)


def claim(client, worker_headers, worker=None) -> dict | None:
    response = client.post("/api/worker/claim", headers=worker_headers, json=worker or WORKER)
    if response.status_code == 204:
        return None
    assert response.status_code == 200, response.text
    return response.json()


def box_glb(extents=(1.0, 0.6, 0.6), offset=(0.3, 0.2, -0.1)) -> bytes:
    """A real mesh: a box of the given size (x, y, z), off-centre and floating like raw engine output."""
    import trimesh

    box = trimesh.creation.box(extents=extents)
    box.apply_translation(offset)
    return trimesh.Scene(box).export(file_type="glb")


def stamped(glb: bytes, version: str | None = None) -> bytes:
    """The file with the mark of the light-file tool, as if that version (default: today's) had made it."""
    from naqshkaar_dashboard import mesh, webmodel

    gltf, binary = mesh.read_glb(glb)
    gltf["asset"] = {**gltf["asset"], "extras": {"naqshkaar_light": version or webmodel.version()}}
    return mesh.write_glb(gltf, binary)
