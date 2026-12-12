"""Keys, scopes, health, and the contract with the scraper's tables."""

from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import scraper
from naqshkaar_dashboard.models import ApiKey


def test_health_needs_no_key_and_reports_the_contract(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True and body["database"] == "ok" and body["contract"] == []


def test_admin_routes_refuse_a_missing_unknown_or_worker_key(client, W):
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs", headers={"X-API-Key": "nqk_nope"}).status_code == 401
    response = client.get("/api/jobs", headers=W)
    assert response.status_code == 403 and "'admin' is needed" in response.json()["detail"]


def test_worker_routes_refuse_an_admin_key(client, A):
    response = client.post("/api/worker/hello", headers=A, json={"worker_id": "x"})
    assert response.status_code == 403


def test_a_revoked_key_stops_working_at_once(client, db, W):
    assert client.post("/api/worker/hello", headers=W, json={"worker_id": "x"}).status_code == 200
    with Session(db) as s:
        s.query(ApiKey).update({"revoked_at": datetime.now(UTC)})
        s.commit()
    assert client.post("/api/worker/hello", headers=W, json={"worker_id": "x"}).status_code == 401


def test_using_a_key_records_when_it_was_last_used(client, db, A):
    client.get("/api/jobs", headers=A)
    with Session(db) as s:
        assert s.query(ApiKey).one().last_used_at is not None


def test_the_contract_holds_on_the_scraper_tables(db):
    with db.connect() as conn:
        assert scraper.verify_contract(conn) == []


def test_a_renamed_scraper_column_is_reported_clearly(db):
    with db.begin() as conn:
        conn.execute(text("ALTER TABLE public.product_images RENAME COLUMN position TO pos"))
    try:
        with db.connect() as conn:
            problems = scraper.verify_contract(conn)
        assert problems == [
            "public.product_images has no column(s) position: the scraper's schema changed; "
            "update naqshkaar_dashboard/scraper.py"
        ]
    finally:
        with db.begin() as conn:
            conn.execute(text("ALTER TABLE public.product_images RENAME COLUMN pos TO position"))


def test_a_missing_scraper_table_says_which_migrations_to_run(db):
    with db.begin() as conn:
        conn.execute(text("ALTER TABLE public.stores RENAME TO stores_away"))
    try:
        with db.connect() as conn:
            problems = scraper.verify_contract(conn)
        assert len(problems) == 1 and "run the scraper's migrations first" in problems[0]
    finally:
        with db.begin() as conn:
            conn.execute(text("ALTER TABLE public.stores_away RENAME TO stores"))
