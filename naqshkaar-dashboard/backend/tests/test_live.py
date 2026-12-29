"""What people do to products in the app: publish again, update, hide, show, delete; and a connection that breaks."""

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from fake_supabase import KEY
from helpers import do_task
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Publication
from naqshkaar_dashboard.services import bulk, publish
from naqshkaar_dashboard.supabase import Supabase
from test_publish import approved_model, supa  # noqa: F401 - a fixture


@pytest.fixture
def one(client, A, W, make_product, supa, monkeypatch, store):  # noqa: F811
    """A product with an approved model; tasks talk to the same fake Supabase and the same fake store."""
    import httpx

    from naqshkaar_dashboard.services import make

    monkeypatch.setattr(bulk, "supabase_client", lambda: Supabase("https://sb.test", KEY, "naqshkaar-products", "products",
                                                                  transport=httpx.MockTransport(supa)))  # fmt: skip
    monkeypatch.setattr(make, "picture_client", lambda: httpx.Client(transport=httpx.MockTransport(store)))
    product = make_product(title="Billy Sofa")
    approved_model(client, A, W, product)
    return product["id"]


def do(client, A, product, action, expect="published", **more):
    answer = client.post(f"/api/products/{product}/live", headers=A, json={"action": action, **more})
    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == expect, answer.json()
    return answer.json()


def state(client, A, product):
    return next(i for i in client.get("/api/publish", headers=A).json()["items"] if i["product_id"] == product)


def used(supa) -> set[str]:  # noqa: F811
    return set().union(*(publish.files_in(r) for r in supa.rows)) if supa.rows else set()


def test_publish_again_with_nothing_changed_gives_new_addresses_and_leaves_no_old_file(client, A, one, supa):  # noqa: F811
    assert state(client, A, one)["state"] == "ready"
    first = do(client, A, one, "publish")
    assert do(client, A, one, "publish", expect="skipped")["message"] == "Already published, and nothing has changed."
    again = do(client, A, one, "again")
    assert again["model_path"] != first["model_path"] and again["thumbnail_path"] != first["thumbnail_path"]
    [row] = supa.rows
    assert row["model_path"] == again["model_path"] and set(supa.files) == used(supa)
    third = do(client, A, one, "again")
    assert third["model_path"] not in (first["model_path"], again["model_path"]) and set(supa.files) == used(supa)


def test_a_change_here_shows_what_differs_and_publishing_brings_it(client, A, one, supa):  # noqa: F811
    do(client, A, one, "publish")
    client.patch(f"/api/products/{one}", headers=A, json={"version": 0, "changes": {"title": "Billy, two seats", "price": "950"}})
    now = state(client, A, one)
    assert now["state"] == "update_ready" and now["changed"] == {
        "name": {"app": "Billy Sofa", "here": "Billy, two seats"}, "price": {"app": "1000.00", "here": "950.00"}}  # fmt: skip
    view = client.get(f"/api/products/{one}/app-view", headers=A).json()
    assert view["live_row"]["price"] == "1000.00" and view["row"]["price"] == "950.00" and view["asset_id"]
    assert len(supa.files) == 2  # looking changes nothing
    do(client, A, one, "publish")
    assert supa.rows[0]["name"] == "Billy, two seats" and state(client, A, one)["state"] == "published"


def test_hide_and_show_and_a_price_update_does_not_show_it_again(client, A, one, supa, db):  # noqa: F811
    do(client, A, one, "publish")
    do(client, A, one, "hide")
    assert supa.rows[0]["is_active"] is False and state(client, A, one)["state"] == "hidden"
    assert client.get("/api/products?live=hidden", headers=A).json()["total"] == 1
    do(client, A, one, "hide", expect="skipped")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET price = 800"))
    do(client, A, one, "refresh")
    assert (supa.rows[0]["price"], supa.rows[0]["is_active"]) == ("800.00", False) and state(client, A, one)["state"] == "hidden"
    do(client, A, one, "show")
    assert supa.rows[0]["is_active"] is True and state(client, A, one)["state"] == "published"
    do(client, A, one, "show", expect="skipped")


def test_a_product_the_store_dropped_cannot_be_shown(client, A, one, supa, db):  # noqa: F811
    do(client, A, one, "publish")
    do(client, A, one, "hide")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET is_active = false"))
    assert "does not sell it" in do(client, A, one, "show", expect="skipped")["message"]


def test_deleting_from_the_app_needs_the_name_and_keeps_the_history(client, A, one, supa):  # noqa: F811
    do(client, A, one, "publish")
    url = f"/api/products/{one}/live"
    for name in (None, "Billy"):
        assert client.post(url, headers=A, json={"action": "delete", "name": name}).status_code == 409
    assert do(client, A, one, "delete", expect="dry_run", dry_run=True) and len(supa.rows) == 1
    do(client, A, one, "delete", name="billy sofa")
    assert supa.rows == [] and supa.files == {}
    assert state(client, A, one)["state"] == "ready"
    with Session(get_engine()) as s:
        assert [p.action for p in s.query(Publication).order_by(Publication.id)] == ["publish", "delete"]
    assert [p["status_3d"] for p in client.get("/api/products", headers=A).json()["items"]] == ["approved"]
    do(client, A, one, "publish")  # and it can come back
    assert len(supa.rows) == 1
    for action in ("hide", "refresh"):
        do(client, A, one, action)


def test_what_is_not_in_the_app_cannot_be_hidden_or_deleted(client, A, one):
    for body in ({"action": "hide"}, {"action": "refresh"}, {"action": "delete", "name": "Billy Sofa"}):
        answer = client.post(f"/api/products/{one}/live", headers=A, json=body)
        assert answer.status_code == 409 and "not in the app" in answer.json()["detail"]


# ---------------------------------------------------------------- the connection breaks


@pytest.mark.parametrize("answer_lost", [False, True], ids=["refused", "answer lost"])
@pytest.mark.parametrize("action", ["publish", "again", "hide", "refresh", "delete"])
def test_whatever_step_breaks_the_app_keeps_a_whole_version_and_the_next_try_cleans_up(client, A, one, supa, action, answer_lost):  # noqa: F811
    """Break at request 0, 1, 2 ... until one goes through. After every break the app has one whole version (or, when only
    the answer to the last step was lost, the new one); after the next try no file is left that no row uses."""
    if action != "publish":
        do(client, A, one, "publish")
    body = {"action": action} | ({"name": "Billy Sofa"} if action == "delete" else {})
    for step in range(12):
        supa.break_at, supa.answer_lost = step, answer_lost
        result = client.post(f"/api/products/{one}/live", headers=A, json=body)
        broke, supa.break_at = supa.break_at < 0, None
        for row in supa.rows:
            assert publish.files_in(row) <= set(supa.files), f"step {step}: the app's row points to a file that is gone"
        if result.status_code == 200 and result.json()["status"] == "published":
            break
        assert broke, result.text
        assert len(supa.rows) <= 1
    else:
        pytest.fail("it never went through")
    if action == "delete":
        assert supa.rows == []
        do(client, A, one, "publish")
        do(client, A, one, "delete", name="Billy Sofa")
    else:
        assert len(supa.rows) == 1
        if action == "hide":
            do(client, A, one, "show")  # what a person hid stays hidden until somebody shows it
        do(client, A, one, "again")  # the next change takes away what the broken ones left
    assert set(supa.files) == used(supa)


def test_a_row_that_was_written_although_we_were_told_otherwise_is_found_again(client, A, one, supa):  # noqa: F811
    """The answer to the very last request is lost: the row is there, but we do not know. The next try must not make a
    second one, nor take it for a row somebody entered by hand."""
    requests = len(supa.calls)
    do(client, A, one, "publish")
    needed = len(supa.calls) - requests
    do(client, A, one, "delete", name="Billy Sofa")
    supa.break_at, supa.answer_lost = needed - 1, True
    assert do(client, A, one, "publish", expect="failed")
    supa.break_at = None
    assert len(supa.rows) == 1
    do(client, A, one, "publish")
    assert len(supa.rows) == 1 and set(supa.files) == used(supa)


# ---------------------------------------------------------------- many at once


def test_many_at_once_one_that_fails_does_not_hold_up_the_others(client, A, W, one, make_product, supa):  # noqa: F811
    other, none = make_product(title="Second"), make_product(title="No model")
    approved_model(client, A, W, other)
    ids = [one, none["id"], other["id"]]
    ask = lambda **b: client.post("/api/products/bulk", headers=A, json={"product_ids": ids, **b}).json()["task"]["id"]  # noqa: E731
    task = do_task(client, A, ask(action="publish"))
    assert task["result"] == {"done": 2, "of": 3} and "No model: No approved model yet." in task["error"]
    assert sorted(r["name"] for r in supa.rows) == ["Billy Sofa", "Second"]
    ids = [one, other["id"]]
    for action, check in (("hide", lambda: not any(r["is_active"] for r in supa.rows)), ("show", lambda: all(r["is_active"] for r in supa.rows)),
                          ("refresh", lambda: True), ("again", lambda: set(supa.files) == used(supa))):  # fmt: skip
        assert do_task(client, A, ask(action=action))["result"] == {"done": 2, "of": 2}, action
        assert check(), action
    do_task(client, A, ask(action="delete", sure=True))
    assert supa.rows == [] and supa.files == {}


def test_when_the_connection_breaks_the_task_stops_and_goes_on_later_without_doing_anything_twice(client, A, W, one, make_product, supa):  # noqa: F811
    other = make_product(title="Second")
    approved_model(client, A, W, other)
    task_id = client.post("/api/products/bulk", headers=A, json={"product_ids": [one, other["id"]], "action": "publish"}).json()["task"]["id"]
    supa.break_at = 6  # in the middle of the second product
    task = do_task(client, A, task_id, status="failed")
    supa.break_at = None
    assert "1 of 2 are done" in task["error"] and len(supa.rows) == 1
    calls = len(supa.calls)
    client.post(f"/api/tasks/{task_id}/again", headers=A)
    do_task(client, A, task_id)
    assert len(supa.rows) == 2 and set(supa.files) == used(supa)
    assert not any("p1-" in c for c in supa.calls[calls:])  # the first one was not touched again


def test_two_colours_with_the_same_link_get_a_row_each(client, A, W, one, make_product, supa, db):  # noqa: F811
    do(client, A, one, "publish")
    other = make_product(title="Billy Sofa, blue")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET product_url = 'https://shop.test/products/p1' WHERE id = :i"), {"i": other["id"]})
    approved_model(client, A, W, other)
    do(client, A, other["id"], "publish")
    assert sorted(r["name"] for r in supa.rows) == ["Billy Sofa", "Billy Sofa, blue"]


def test_the_app_version_is_made_again_for_one_for_some_and_for_all(client, A, one, supa, db):  # noqa: F811
    do(client, A, one, "publish")
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.assets SET web_version = '1.0.0', metrics = metrics || '{\"web_sha256\": \"old\"}'"))
        conn.execute(text("UPDATE studio.publications SET model_sha256 = 'old'"))
    assert "older tool" in state(client, A, one)["reasons"][0]
    task = client.post("/api/assets/remake-light", headers=A, json={}).json()["task"]
    assert do_task(client, A, task["id"])["result"] == {"done": 1, "of": 1}
    now = state(client, A, one)
    assert now["state"] == "update_ready" and "model" in now["changed"]  # "newer version here"
    assert client.post("/api/assets/remake-light", headers=A, json={}).json()["task"] is None
    chosen = client.post("/api/assets/remake-light", headers=A, json={"asset_ids": [now["asset_id"]]}).json()["task"]
    assert do_task(client, A, chosen["id"])["result"]["done"] == 1
