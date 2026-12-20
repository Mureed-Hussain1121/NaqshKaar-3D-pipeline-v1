"""Review decisions, and publishing approved products to (a fake) Supabase."""

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from fake_supabase import KEY, FakeSupabase
from helpers import WORKER, box_glb, claim, queue
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.deps import supabase_dep
from naqshkaar_dashboard.models import Publication
from naqshkaar_dashboard.services import assets
from naqshkaar_dashboard.storage import get_storage
from naqshkaar_dashboard.supabase import Supabase

NAQSHKAAR_COLUMNS = {
    "name", "category", "type", "description", "brand", "retailer", "product_url", "price", "currency",
    "price_checked_at", "width", "depth", "height", "dimension_unit", "color", "material", "model_path",
    "thumbnail_path", "model_format", "is_active",
}  # fmt: skip


@pytest.fixture
def supa(app):
    fake = FakeSupabase()
    app.dependency_overrides[supabase_dep] = lambda: Supabase(
        "https://sb.test", KEY, "naqshkaar-products", "products", transport=__import__("httpx").MockTransport(fake)
    )
    return fake


def checked_model(client, A, W, product, extents=(1.0, 0.6, 0.6)) -> str:
    queue(client, A, product, engine="trellis2")  # a real engine: mock models are never published
    job = claim(client, W)
    response = client.post(f"/api/worker/jobs/{job['job_id']}/result", headers=W,
                           data={"worker_id": WORKER["worker_id"]}, files={"file": ("m.glb", box_glb(extents))})
    asset_id = response.json()["asset_id"]
    assets.check_pending(get_engine(), get_storage())
    return asset_id


def approved_model(client, A, W, product) -> str:
    asset_id = checked_model(client, A, W, product)
    response = client.post(f"/api/assets/{asset_id}/review", headers=A, json={"decision": "approve", "front_ok": True})
    assert response.status_code == 200, response.text
    return asset_id


def model_columns(db, product_id):
    with db.connect() as conn:
        return conn.execute(text("SELECT model_status, model3d_url, needs_model_refresh FROM public.products "
                                 "WHERE id = :i"), {"i": product_id}).one()  # fmt: skip


def publish(client, A, product_id, **options):
    response = client.post(f"/api/products/{product_id}/publish", headers=A, json=options)
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------- review


def test_approving_marks_the_product_verified_for_the_3d_side_and_rejecting_undoes_it(client, A, W, make_product, db):
    product = make_product()
    asset_id = approved_model(client, A, W, product)
    assert model_columns(db, product["id"])[0] == "verified"
    detail = client.get(f"/api/assets/{asset_id}", headers=A).json()
    assert detail["status"] == "approved" and detail["reviewed_by"] == "test admin"
    client.post(f"/api/assets/{asset_id}/review", headers=A, json={"decision": "reject", "note": "legs missing"})
    assert model_columns(db, product["id"])[0] == "needs_model"


def test_only_a_model_waiting_for_review_can_be_approved(client, A, W, make_product):
    asset_id = checked_model(client, A, W, make_product(width=200, depth=90, height=85), extents=(0.5, 1.0, 0.5))
    response = client.post(f"/api/assets/{asset_id}/review", headers=A, json={"decision": "approve", "front_ok": True})
    assert response.status_code == 409 and "needs_correction" in response.json()["detail"]


def test_a_size_change_after_the_check_makes_the_model_stale(client, A, W, make_product, db):
    product = make_product()
    asset_id = checked_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET width_cm = 125 WHERE id = :i"), {"i": product["id"]})
    response = client.post(f"/api/assets/{asset_id}/review", headers=A, json={"decision": "approve", "front_ok": True})
    assert response.status_code == 409 and "Check it again" in response.json()["detail"]
    assert client.get(f"/api/assets/{asset_id}", headers=A).json()["status"] == "stale"
    client.post(f"/api/assets/{asset_id}/check-again", headers=A)
    assets.check_pending(get_engine(), get_storage())
    again = client.get(f"/api/assets/{asset_id}", headers=A).json()
    assert again["status"] == "in_review" and again["fitted_extents_m"]["width"] == pytest.approx(1.25)


def test_turning_a_model_checks_it_again_with_the_new_orientation(client, A, W, make_product):
    asset_id = checked_model(client, A, W, make_product())
    turned = client.post(f"/api/assets/{asset_id}/turn", headers=A, json={"degrees": 180}).json()
    assert (turned["status"], turned["yaw_deg"]) == ("received", 180)
    assets.check_pending(get_engine(), get_storage())
    assert client.get(f"/api/assets/{asset_id}", headers=A).json()["status"] == "in_review"
    assert client.post(f"/api/assets/{asset_id}/turn", headers=A, json={"degrees": 45}).status_code == 422


# ---------------------------------------------------------------- publishing


def test_publishing_uploads_both_files_and_writes_exactly_naqshkaars_columns(client, A, W, make_product, db, supa):
    product = make_product(title="Billy 2 Seater Sofa")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET brand = 'Furniture', description = 'A sofa.', "
                          "color = 'Red', material = 'Fabric' WHERE id = :i"), {"i": product["id"]})  # fmt: skip
    asset_id = approved_model(client, A, W, product)
    result = publish(client, A, product["id"])
    assert result["status"] == "published", result
    version = asset_id.replace("-", "")[:8]
    assert result["model_path"] == f"models/sofa/p1-{version}.glb"
    assert result["thumbnail_path"] == f"thumbnails/sofa/p1-{version}.webp"
    glb, glb_type = supa.files[result["model_path"]]
    webp, webp_type = supa.files[result["thumbnail_path"]]
    assert glb[:4] == b"glTF" and glb_type == "model/gltf-binary"
    assert webp[:4] == b"RIFF" and webp[8:12] == b"WEBP" and webp_type == "image/webp"
    [row] = supa.rows
    assert set(row) - {"id", "created_at", "updated_at"} == NAQSHKAAR_COLUMNS  # nothing Naqshkaar does not expect
    assert row["updated_at"]  # set by us, not left to a database default
    assert (row["name"], row["category"], row["retailer"], row["brand"]) == ("Billy 2 Seater Sofa", "sofa", "Habitt", None)
    assert (row["width"], row["depth"], row["height"], row["dimension_unit"]) == ("119.4", "71.1", "71.1", "cm")
    assert (row["model_format"], row["is_active"], row["currency"], row["price"]) == ("glb", True, "PKR", "1000.00")
    status, url, refresh = model_columns(db, product["id"])
    assert url == f"https://sb.test/storage/v1/object/public/naqshkaar-products/{result['model_path']}"
    [item] = client.get("/api/products", headers=A).json()["items"]
    assert item["status_3d"] == "published"


def test_a_row_this_dashboard_did_not_create_is_never_overwritten(client, A, W, make_product, supa):
    product = make_product()
    supa.rows.append({"id": "hand-made", "product_url": "https://shop.test/products/p1",
                      "name": "Entered by hand", "model_path": "models/sofas/precious.glb"})  # fmt: skip
    approved_model(client, A, W, product)
    result = publish(client, A, product["id"])
    assert result["status"] == "skipped" and "did not create" in result["message"]
    assert supa.files == {} and supa.rows[0]["name"] == "Entered by hand"
    forced = publish(client, A, product["id"], overwrite_manual=True)
    assert forced["status"] == "published" and supa.rows[0]["id"] == "hand-made"


def test_a_new_version_updates_the_same_row_and_removes_the_old_files(client, A, W, make_product, supa):
    product = make_product()
    first_asset = approved_model(client, A, W, product)
    first = publish(client, A, product["id"])
    client.post(f"/api/assets/{first_asset}/review", headers=A, json={"decision": "reject"})
    approved_model(client, A, W, product)
    second = publish(client, A, product["id"])
    assert second["status"] == "published" and second["message"] == "Updated."
    assert len(supa.rows) == 1 and supa.rows[0]["model_path"] == second["model_path"]
    assert first["model_path"] not in supa.files and second["model_path"] in supa.files


def test_a_failed_row_write_leaves_no_files_behind_and_is_recorded(client, A, W, make_product, supa, db):
    product = make_product()
    approved_model(client, A, W, product)
    supa.fail_writes = True
    result = publish(client, A, product["id"])
    assert result["status"] == "failed" and "database is down" in result["message"]
    assert supa.files == {} and supa.rows == []
    with Session(db) as s:
        assert s.query(Publication).one().status == "failed"
    assert client.get("/api/products", headers=A).json()["items"][0]["status_3d"] == "approved"


def test_an_estimated_size_or_a_missing_approval_is_never_published(client, A, W, make_product, db, supa):
    product = make_product()
    assert "No approved model" in publish(client, A, product["id"])["message"]
    approved_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET dimension_source = 'category_default' WHERE id = :i"),
                     {"i": product["id"]})  # fmt: skip
    result = publish(client, A, product["id"])
    assert result["status"] == "skipped" and "typical size" in result["message"] and supa.files == {}


def test_a_dry_run_shows_the_row_and_writes_nothing(client, A, W, make_product, supa):
    product = make_product()
    approved_model(client, A, W, product)
    result = publish(client, A, product["id"], dry_run=True)
    assert result["status"] == "dry_run" and set(result["row"]) == NAQSHKAAR_COLUMNS
    assert supa.files == {} and supa.rows == []


def test_without_supabase_settings_nothing_is_attempted(client, A, W, make_product):
    product = make_product()
    approved_model(client, A, W, product)
    result = publish(client, A, product["id"])
    assert result["status"] == "skipped" and "not configured" in result["message"]
    assert publish(client, A, product["id"], dry_run=True)["status"] == "dry_run"


def test_refresh_brings_price_and_stock_up_to_date_without_uploading(client, A, W, make_product, db, supa):
    product = make_product()
    approved_model(client, A, W, product)
    publish(client, A, product["id"])
    files_before = dict(supa.files)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET price = 899, is_active = false WHERE id = :i"),
                     {"i": product["id"]})  # fmt: skip
    assert client.post("/api/publish/refresh", headers=A).json() == {"updated": 1, "failed": 0}
    assert (supa.rows[0]["price"], supa.rows[0]["is_active"]) == ("899.00", False)
    assert supa.files == files_before and len(supa.rows) == 1  # nothing uploaded, nothing deleted


def test_the_overview_says_what_each_approved_product_needs(client, A, W, make_product, db, supa):
    ready, estimated = make_product(title="Ready"), make_product(title="Estimated")
    for p in (ready, estimated):
        approved_model(client, A, W, p)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET dimension_source = 'category_default' WHERE id = :i"),
                     {"i": estimated["id"]})  # fmt: skip
    body = client.get("/api/publish", headers=A).json()
    states = {i["title"]: i["state"] for i in body["items"]}
    assert body["configured"] is True and states == {"Ready": "ready", "Estimated": "blocked"}
    publish(client, A, ready["id"])
    states = {i["title"]: i["state"] for i in client.get("/api/publish", headers=A).json()["items"]}
    assert states["Ready"] == "published"


def test_a_model_from_the_mock_test_engine_is_never_published(client, A, W, make_product, db, supa):
    """Boxes from the test engine must not reach Naqshkaar even if someone approved one."""
    product = make_product()
    approved_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.assets SET engine_code = 'mock'"))
    result = publish(client, A, product["id"])
    assert result["status"] == "skipped" and "mock test engine" in result["message"]
    assert supa.files == {} and supa.rows == []


def test_tests_can_never_reach_the_live_project(env):
    from naqshkaar_dashboard.config import get_settings

    assert get_settings().supabase_service_key == "" and get_settings().supabase_url == ""
    with pytest.raises(AssertionError, match="a test tried to reach"):
        Supabase("https://live.supabase.co", KEY, "b", "products").sample_row()
