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
    response = client.post(
        "/api/jobs",
        headers=admin_headers,
        json={"product_id": product["id"], "engine": engine,
              "image_ids": product["image_ids"][:n], **extra},
    )  # fmt: skip
    assert response.status_code == 201, response.text
    return response.json()


def claim(client, worker_headers, worker=None) -> dict | None:
    response = client.post("/api/worker/claim", headers=worker_headers, json=worker or WORKER)
    if response.status_code == 204:
        return None
    assert response.status_code == 200, response.text
    return response.json()
