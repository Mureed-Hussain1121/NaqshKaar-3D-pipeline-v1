"""What the web UI uses: signing in, the product list with its 3D status, details, the UI itself."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import WORKER, box_glb, claim, make_glb, queue
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import ApiKey, DashboardSession
from naqshkaar_dashboard.services import assets
from naqshkaar_dashboard.storage import get_storage

UI = {"X-Dashboard": "1"}


def sign_in(client, key) -> None:
    response = client.post("/api/session", json={"key": key})
    assert response.status_code == 200, response.text


# ---------------------------------------------------------------- signing in


def test_signing_in_with_an_admin_key_sets_an_httponly_strict_cookie(client, admin_key):
    response = client.post("/api/session", json={"key": f"  {admin_key}  "})  # pasted with spaces
    assert response.json() == {"name": "test admin"}
    cookie = response.headers["set-cookie"].lower()
    assert "nqk_session=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert admin_key not in response.headers["set-cookie"]  # the cookie is a session, not the key
    assert client.get("/api/session").json() == {"name": "test admin"}
    assert client.get("/api/products").status_code == 200


def test_a_worker_key_or_a_wrong_key_cannot_sign_in(client, worker_key):
    assert client.post("/api/session", json={"key": worker_key}).status_code == 403
    assert client.post("/api/session", json={"key": "nqk_wrong"}).status_code == 401
    assert client.get("/api/products").status_code == 401


def test_a_change_through_the_cookie_needs_the_dashboard_header(client, admin_key, make_product):
    sign_in(client, admin_key)
    product = make_product()
    body = {"product_id": product["id"], "engine": "mock", "image_ids": product["image_ids"][:1]}
    refused = client.post("/api/jobs", json=body)
    assert refused.status_code == 403 and "X-Dashboard" in refused.json()["detail"]
    assert client.post("/api/jobs", json=body, headers=UI).status_code == 201


def test_signing_out_ends_the_session(client, admin_key, db):
    sign_in(client, admin_key)
    assert client.delete("/api/session").status_code == 204
    assert client.get("/api/session").json() == {"name": None}  # signed out: an answer, not an error
    assert client.get("/api/products").status_code == 401
    with Session(db) as s:
        assert s.query(DashboardSession).count() == 0


def test_revoking_the_key_ends_its_sessions_at_once(client, admin_key, db):
    sign_in(client, admin_key)
    with Session(db) as s:
        s.query(ApiKey).update({"revoked_at": datetime.now(UTC)})
        s.commit()
    assert client.get("/api/session").json() == {"name": None}
    assert client.get("/api/products").status_code == 401


def test_an_expired_session_is_refused(client, admin_key, db):
    sign_in(client, admin_key)
    with Session(db) as s:
        s.query(DashboardSession).update({"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
        s.commit()
    response = client.get("/api/products")
    assert response.status_code == 401 and "sign in again" in response.json()["detail"]


# ---------------------------------------------------------------- products


def ids(response) -> list[int]:
    assert response.status_code == 200, response.text
    return [p["id"] for p in response.json()["items"]]


def test_each_product_shows_its_3d_status_derived_from_jobs_and_models(client, A, W, make_product):
    untouched = make_product(title="A untouched")
    waiting = make_product(title="B waiting")
    done = make_product(title="C done")
    broken = make_product(title="D broken")
    queue(client, A, done)
    queue(client, A, broken)
    finished = claim(client, W)  # oldest first: C
    client.post(f"/api/worker/jobs/{finished['job_id']}/result", headers=W,
                data={"worker_id": WORKER["worker_id"]}, files={"file": ("m.glb", box_glb())})
    assets.check_pending(get_engine(), get_storage())  # C's model passes its checks: ready for review
    failing = claim(client, W)  # then D
    client.post(f"/api/worker/jobs/{failing['job_id']}/fail", headers=W,
                json={"worker_id": WORKER["worker_id"], "error": "bad", "retryable": False})
    queue(client, A, waiting)  # B stays in the queue

    items = {p["title"]: p for p in client.get("/api/products", headers=A).json()["items"]}
    assert {t: p["status_3d"] for t, p in items.items()} == {
        "A untouched": "none", "B waiting": "generating", "C done": "model_ready", "D broken": "failed",
    }  # fmt: skip
    assert items["C done"]["latest_asset_id"] and items["A untouched"]["latest_asset_id"] is None
    assert ids(client.get("/api/products?status_3d=none", headers=A)) == [untouched["id"]]
    stats = client.get("/api/stats", headers=A).json()["catalogue"]
    assert (stats["products"], stats["no_model"], stats["generating"], stats["model_ready"], stats["failed"]) == (
        4, 1, 1, 1, 1,
    )  # fmt: skip


def test_a_new_job_on_a_product_with_a_model_shows_as_generating(client, A, W, make_product):
    product = make_product()
    queue(client, A, product)
    job = claim(client, W)
    client.post(f"/api/worker/jobs/{job['job_id']}/result", headers=W,
                data={"worker_id": WORKER["worker_id"]}, files={"file": ("m.glb", make_glb())})
    queue(client, A, product)  # trying again, e.g. another engine
    [item] = client.get("/api/products", headers=A).json()["items"]
    assert item["status_3d"] == "generating" and item["latest_asset_id"]  # the old model is still known


def test_the_list_filters_sorts_and_pages(client, A, make_product, db):
    make_product(title="Billy Sofa")
    make_product(title="Arlo Chair")
    gone = make_product(title="Old Sofa", active=False)
    flagged = make_product(title="Rubic 50% Sofa")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET needs_review = true, review_reasons = "
                          "'{category_conflict:armchairs}' WHERE id = :i"), {"i": flagged["id"]})  # fmt: skip
    titles = lambda r: [p["title"] for p in r.json()["items"]]  # noqa: E731
    assert titles(client.get("/api/products?search=sofa", headers=A)) == ["Billy Sofa", "Rubic 50% Sofa"]
    assert titles(client.get("/api/products?search=50%25", headers=A)) == ["Rubic 50% Sofa"]  # % is literal
    assert titles(client.get("/api/products?needs_review=true", headers=A)) == ["Rubic 50% Sofa"]
    assert gone["id"] in ids(client.get("/api/products?include_inactive=true", headers=A))
    assert titles(client.get("/api/products?sort=title&descending=true&limit=2", headers=A)) == [
        "Rubic 50% Sofa", "Billy Sofa",
    ]  # fmt: skip
    page = client.get("/api/products?sort=title&limit=1&offset=1", headers=A).json()
    assert page["total"] == 3 and [p["title"] for p in page["items"]] == ["Billy Sofa"]
    assert client.get("/api/products?sort=password", headers=A).status_code == 422
    assert client.get("/api/products?status_3d=nope", headers=A).status_code == 422


def test_unmapped_products_can_be_listed_on_their_own(client, A, make_product, db):
    lost = make_product(title="Mystery")
    make_product(title="Known")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET category_id = NULL WHERE id = :i"), {"i": lost["id"]})
    assert ids(client.get("/api/products?category=unmapped", headers=A)) == [lost["id"]]
    assert [c["slug"] for c in client.get("/api/categories", headers=A).json()] == ["sofa"]


def test_the_detail_has_everything_the_dialog_shows(client, A, W, make_product):
    product = make_product(pictures=("front.jpg", "side.jpg"))
    queue(client, A, product, n=2)
    job = claim(client, W)
    client.post(f"/api/worker/jobs/{job['job_id']}/result", headers=W,
                data={"worker_id": "gpu-1"}, files={"file": ("m.glb", make_glb())})
    detail = client.get(f"/api/products/{product['id']}", headers=A).json()
    assert detail["dimensions"] == {"width_cm": 119.4, "depth_cm": 71.1, "height_cm": 71.1,
                                    "source": "scraped_spec", "confidence": "high"}  # fmt: skip
    assert [i["is_primary"] for i in detail["images"]] == [True, False]
    assert detail["category"] == {"slug": "sofa", "name": "Sofas"} and detail["store"]["name"] == "Habitt"
    assert len(detail["jobs"]) == 1 and detail["jobs"][0]["status"] == "uploaded"
    [asset] = detail["assets"]
    assert asset["file_url"] == f"/api/assets/{asset['id']}/file" and asset["size_bytes"] > 0
    glb = client.get(asset["file_url"], headers=A)
    assert glb.status_code == 200 and glb.content[:4] == b"glTF"
    assert glb.headers["content-type"] == "model/gltf-binary"
    assert client.get("/api/products/999999", headers=A).status_code == 404


def test_the_job_list_names_the_product(client, A, make_product):
    queue(client, A, make_product(title="Billy 2 Seater Sofa"))
    [item] = client.get("/api/jobs", headers=A).json()["items"]
    assert item["product_title"] == "Billy 2 Seater Sofa"


# ---------------------------------------------------------------- the web UI itself


def test_the_built_ui_is_served_and_deep_links_open_the_app(client):
    dist = Path(get_settings().frontend_dist)
    assert client.get("/").status_code == 404  # not built yet: a clear message
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    assert "id=root" in client.get("/").text
    assert "id=root" in client.get("/generate/12").text  # a reload on a deep link
    assert client.get("/assets/app.js").text == "console.log(1)"
    assert client.get("/api/nothing-here").status_code == 404  # never index.html for the API
    assert "id=root" in client.get("/../../etc/passwd").text  # no escape from dist


@pytest.mark.parametrize(
    "path",
    [
        "%5C%5C10.0.0.9%5Cshare%5Cx",
        "%2F%2F10.0.0.9%2Fshare%2Fx",
        "%2Fetc%2Fpasswd",
        "D:%5Cx",
        "a%5C..%5Cb",
        "x%00y",
    ],
)
def test_a_path_of_another_computer_is_never_opened(client, monkeypatch, path):
    """On Windows, looking at a network path makes the computer sign in there. The page is answered without looking."""
    dist = Path(get_settings().frontend_dist)
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    looked, resolve = [], Path.resolve

    def spy(self, *args, **kwargs):
        looked.append(str(self))
        return resolve(dist / "index.html")

    monkeypatch.setattr(Path, "resolve", spy)
    assert "id=root" in client.get("/" + path).text
    assert looked == []
