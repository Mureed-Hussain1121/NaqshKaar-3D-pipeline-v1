"""What the review of 2026-12-29 found, one test for each: two changes of the app at once, pictures in the bin, hidden
products, failed work tried again, a run of the scraper that ended meanwhile, pieces that go or get their old name back."""

import json
import threading
import uuid
from datetime import datetime

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from fake_supabase import KEY
from helpers import do_task
from naqshkaar_dashboard import scraper
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset, ProductPicture, Task
from naqshkaar_dashboard.services import (
    bin,
    bulk,
    dress,
    edits,
    flow,
    jobs,
    pictures,
    pieces,
    publish,
    stores,
    tasks,
    upkeep,
)
from naqshkaar_dashboard.services.jobs import JobError
from naqshkaar_dashboard.storage import get_storage
from naqshkaar_dashboard.supabase import Supabase
from test_changes import change, get, more_categories, store_row  # noqa: F401 - more_categories is a fixture
from test_live import do, one, state  # noqa: F401 - `one` is a fixture
from test_pieces import SEAT, SOFA, photo, piece, sofas, the_set, upload, write_pieces  # noqa: F401 - `sofas` is a fixture
from test_publish import approved_model, supa  # noqa: F401 - `supa` is a fixture
from test_split import glb
from test_stores import asked, folder, start  # noqa: F401 - `folder` is a fixture


@pytest.fixture
def s(db):
    with Session(get_engine()) as session:
        yield session


# ------------------------------------------------------------------------------ the app


def test_a_change_never_takes_away_the_files_of_one_that_is_still_uploading(client, A, W, one, make_product, supa, db):  # noqa: F811
    other = make_product(title="Nimoy Sofa")
    approved_model(client, A, W, other)
    between, going_on = threading.Event(), threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/rest/v1/products"):  # its files are there, its row is not
            between.set()
            assert going_on.wait(20)
        return supa(request)

    def publish_with(answer, product_id, out):
        client_ = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=photo([(100, 100, 900, 800)]))))
        with Session(get_engine()) as session:
            there = Supabase("https://sb.test", KEY, "naqshkaar-products", "products", transport=httpx.MockTransport(answer))
            out.append(publish.publish_product(session, get_storage(), there, client_, product_id, by="test"))
            session.commit()

    first, second = [], []
    slowly = threading.Thread(target=publish_with, args=(slow, one, first))
    slowly.start()
    assert between.wait(20)
    meanwhile = threading.Thread(target=publish_with, args=(supa, other["id"], second))
    meanwhile.start()
    meanwhile.join(1.5)
    going_on.set()
    slowly.join(20)
    meanwhile.join(20)
    assert [r.status for r in first + second] == ["published", "published"], (first, second)
    assert {p for row in supa.rows for p in publish.files_in(row)} == set(supa.files)  # every row has its files


def test_a_hidden_product_stays_hidden_until_somebody_shows_it(client, A, one, supa):  # noqa: F811
    do(client, A, one, "publish")
    do(client, A, one, "hide")
    client.patch(f"/api/products/{one}", headers=A, json={"version": 0, "changes": {"title": "Billy, newer"}})
    for action in ("publish", "again"):
        assert "Show it again first" in do(client, A, one, action, expect="skipped")["message"]
    assert supa.rows[0]["is_active"] is False and state(client, A, one)["state"] == "hidden"
    do(client, A, one, "show")
    do(client, A, one, "publish")
    assert supa.rows[0]["is_active"] is True and supa.rows[0]["name"] == "Billy, newer"


def test_the_page_of_a_product_in_the_app_knows_when_the_file_changed(client, A, one, s):  # noqa: F811
    def version():
        return client.get(f"/api/products/{one}/app-view", headers=A).json()["model_version"]

    before = version()
    asset = s.scalar(select(Asset))
    asset.metrics = {**asset.metrics, "web_sha256": "f" * 64}
    s.commit()
    assert before and version() == "f" * 12


# ------------------------------------------------------------------------------ pictures


def test_a_picture_in_the_bin_is_not_fetched_again_and_stops_nothing(client, A, make_product, s):
    product = make_product()["id"]
    rows = pictures.sync(s, product)
    s.commit()
    bin.put(s, "picture", str(rows[0].id), "me")
    s.commit()
    again = pictures.sync(s, product)  # it was an IntegrityError
    s.commit()
    assert rows[0].id not in [p.id for p in again] and len(again) == len(rows) - 1


@pytest.mark.parametrize("how", ["not_this", "bin"])
def test_a_picture_a_person_refused_is_not_the_photo_in_the_app(make_product, s, how):
    product = make_product()["id"]
    rows = sorted(pictures.sync(s, product), key=lambda p: p.position)
    primary = s.scalar(select(scraper.product_images.c.source_url)
                       .where(scraper.product_images.c.product_id == product, scraper.product_images.c.is_primary))  # fmt: skip
    assert publish.product_photo(s, product)[1] == primary
    wrong = next(p for p in rows if p.source_url == primary)
    if how == "bin":
        bin.put(s, "picture", str(wrong.id), "me")
    else:
        wrong.mark = "not_this"
    s.flush()
    url = publish.product_photo(s, product)[1]
    assert url != primary and (url is None or url in [p.source_url for p in rows])


def test_without_its_main_picture_a_product_gets_the_next_one(make_product, s):
    product = make_product()["id"]
    rows = pictures.sync(s, product)
    for picture in rows:
        picture.stored_path, picture.score = f"pictures/{picture.id}.png", 1.0
    s.flush()
    main = pictures.preselect(s, product)
    bin.put(s, "picture", str(main.id), "me")
    now = pictures.chosen(s, product)
    assert (now is not None and now.id != main.id) if len(rows) > 1 else now is None


def test_the_photo_of_a_whole_set_is_never_cut_out_for_one_piece_by_itself(client, A, sofas, s):  # noqa: F811
    whole = client.post(f"/api/products/{sofas}/pictures", headers=A, files={"file": ("set.png", photo([(50, 300, 700, 800), (704, 350, 1100, 800)]))}).json()
    copy = client.post(f"/api/pictures/{whole['id']}/piece", headers=A, json={"piece": "one seater", "cut_out": True}).json()

    class Remover:
        name, licence = "test", "test"

        def masks(self, files):
            from PIL import Image

            return [Image.new("L", Image.open(f).size, 255) for f in files]

    flow.cut_best(s, get_storage(), Remover(), sofas)
    row = s.get(ProductPicture, copy["id"])
    assert row.cutout_path is None
    pictures.cut_out(s, get_storage(), Remover(), [row])  # the menu's "Cut out now"
    assert row.cutout_path is None
    refused = client.post(f"/api/pictures/{copy['id']}/cut-out", headers=A)
    assert refused.status_code == 409 and "the whole set" in refused.json()["detail"]


def test_a_picture_of_something_else_never_goes_to_the_gpu(make_product, s):
    product = make_product()["id"]
    rows = pictures.sync(s, product)
    if len(rows) < 2:
        s.add(ProductPicture(product_id=product, source_url="https://shop.test/second.jpg", scores={}, cutout_meta={}, chosen=False, confirmed={}, listed=True, position=9))
        s.flush()
        rows = pictures.all_of(s, product)
    for picture in rows:
        picture.stored_path = picture.cutout_path = f"cutouts/{picture.id}.png"
        get_storage().write(picture.cutout_path, photo([(300, 200, 900, 700)], "RGBA"))
    rows[1].mark = "not_this"
    s.flush()
    assert rows[1].id not in [p.id for p in jobs._further_cutouts(s, get_storage(), rows[0])]


# ------------------------------------------------------------------------------ what waits for a person


def test_a_strange_change_is_decided_on_the_stores_page_only(client, A, make_product, db):
    product = make_product()["id"]
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET review_reasons = '{change_held:price}', needs_review = true WHERE id = :i"), {"i": product})
    with Session(get_engine()) as session, pytest.raises(JobError, match="Stores page"):
        edits.accept_reason(session, product, "change_held:price", "me", version=None)
    assert get(client, A, product)["review_reasons"] == ["change_held:price"]


def test_no_model_is_made_for_a_product_in_the_bin(make_product, s):
    product = make_product()["id"]
    bin.put(s, "product", str(product), "me")
    s.flush()
    with pytest.raises(JobError, match="in the bin"):
        jobs.product_for_a_model(s, product)


# ------------------------------------------------------------------------------ work that is tried again


def test_what_went_wrong_is_done_again_and_what_went_well_is_not(client, A, W, one, make_product, supa, monkeypatch):  # noqa: F811
    other = make_product(title="Nimoy Sofa")
    approved_model(client, A, W, other)
    seen = []
    real = bulk.live_action

    def failing(db, storage, there, client_, product_id, action, **kw):
        seen.append(product_id)
        if product_id == other["id"] and len(seen) < 3:
            return publish.Result(product_id, "skipped", "Naqshkaar's own check could not run")
        return real(db, storage, there, client_, product_id, action, **kw)

    monkeypatch.setattr(bulk, "live_action", failing)
    answer = client.post("/api/products/bulk", headers=A, json={"product_ids": [one, other["id"]], "action": "publish"})
    assert answer.status_code == 200, answer.text
    task = do_task(client, A, answer.json()["task"]["id"])
    assert task["message"] == "1 of 2 done" and "could not run" in task["error"]
    with Session(get_engine()) as session:
        again = session.get(Task, task["id"])
        assert again.finished_items == [str(one)]  # the other one is not finished
        again.status = "failed"
        tasks.again(session, again, "me")
        session.commit()
    done = do_task(client, A, task["id"])
    assert seen == [one, other["id"], other["id"]] and done["status"] == "done"
    assert len(supa.rows) == 2


# ------------------------------------------------------------------------------ the scraper


def test_a_run_that_ended_while_the_dashboard_was_closed_is_read_and_not_run_again(client, A, folder):  # noqa: F811
    number = start(client, A)
    log = get_storage().root / "scraper" / f"{number}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    said = [{"event": "start", "store": "habitt"}, {"event": "request", "number": 9},
            {"event": "end", "status": "success", "counts": {"products": 5}, "notes": [], "requests": 9}]  # fmt: skip
    log.write_text("\n".join(json.dumps(x) for x in said) + "\n", encoding="utf-8")
    assert "9 request(s)" in do_task(client, A, number)["message"]
    assert not (folder / "asked.jsonl").exists()  # the store was not asked a second time


def test_try_again_is_a_new_run_and_the_first_ones_words_stay(client, A, folder):  # noqa: F811
    (folder / "mode").write_text("error")
    number = start(client, A)
    do_task(client, A, number, status="failed")
    (folder / "mode").write_text("good")
    assert client.post(f"/api/tasks/{number}/again", headers=A).status_code in (200, 201)
    assert do_task(client, A, number)["status"] == "done"
    assert len(asked(folder)) == 2
    place = get_storage().root / "scraper"
    assert sorted(p.name for p in place.glob(f"{number}*.jsonl")) == [f"{number}-1.jsonl", f"{number}.jsonl"]
    assert client.get(f"/api/stores/runs/{number}/log", headers=A).json()["lines"][-1]["event"] == "end"


def test_a_run_missed_late_in_the_evening_is_made_up_for_after_midnight(client, A, folder, s):  # noqa: F811
    client.put("/api/settings/prices_every_day", headers=A, json={"value": {"on": True, "at": "22:00", "stores": ["habitt"]}})

    def at(day, hour):
        return datetime(2026, 12, day, hour).astimezone()

    assert stores.due(s, at(29, 21)) == []
    assert stores.start_due(s, at(30, 7)) == 1  # 9 hours late, and it is the 29th's
    s.flush()
    task = s.scalar(select(Task).where(Task.kind == "scrape"))
    assert task.params["daily"] == "2026-12-29 habitt"
    task.status = "done"
    s.flush()
    assert stores.due(s, at(30, 9)) == [] and stores.due(s, at(30, 22)) == ["habitt"]


# ------------------------------------------------------------------------------ pieces of a set


def test_the_main_piece_can_be_taken_out_of_a_set(client, A, sofas, s):  # noqa: F811
    main, seat = upload(client, A, sofas, glb((2.0, 0.8, 0.9, 0, 0))), upload(client, A, sofas, glb((0.9, 0.8, 0.85, 0, 0)), "one seater")
    for key in (None, "one seater"):  # each has a chosen picture: it was a server error
        s.add(ProductPicture(product_id=sofas, source_url=f"https://shop.test/{key}.jpg", piece=key, scores={}, cutout_meta={}, chosen=True,
                             confirmed={}, listed=True, position=0))  # fmt: skip
    s.commit()
    write_pieces(client, A, sofas, {**SEAT, "was": "one seater"}, {**SEAT, "name": "Stool", "width": "40", "depth": "40", "height": "40"})
    found = {p["key"]: p for p in the_set(client, A, sofas)["pieces"]}
    assert found["one seater"]["main"] and [m["id"] for m in found["one seater"]["models"]] == [seat]
    s.expire_all()
    assert s.scalar(select(Asset.piece).where(Asset.id == uuid.UUID(main))) == "three seater (before)"
    assert [p.source_url for p in s.scalars(select(ProductPicture).where(ProductPicture.product_id == sofas, ProductPicture.chosen))] == [
        "https://shop.test/one seater.jpg"]  # fmt: skip


def test_back_to_the_stores_pieces_brings_their_models_along(client, A, make_product, db):
    store = [{**SOFA, "width": "200"}, {**SEAT}]
    product = make_product(title="Harold Sofa Set", width=200, depth=90, height=80)["id"]
    with db.begin() as conn:
        conn.execute(update(scraper.products).where(scraper.products.c.id == product).values(components=store))
    model = upload(client, A, product, glb((0.9, 0.8, 0.85, 0, 0)), "one seater")
    write_pieces(client, A, product, {**SOFA, "width": "220", "was": "three seater"}, {**SEAT, "name": "Armchair", "was": "one seater"})
    assert [m["id"] for m in piece(client, A, product, "armchair")["models"]] == [model]
    assert get(client, A, product)["dimensions"]["width_cm"] == 220
    change(client, A, product, 1, reset=["components"])
    assert [m["id"] for m in piece(client, A, product, "one seater")["models"]] == [model]
    shown = get(client, A, product)
    assert shown["dimensions"]["width_cm"] == 200 and shown["edits"]["changed"] == {}  # the size was the pieces' doing


def test_which_piece_is_which_after_a_new_name():
    ours = [{"name": "Nightstand", "width": "50", "depth": "40", "height": "55"}, {"name": "Bed", "width": "193", "depth": "210", "height": "110"},
            {"name": "New bench", "width": "120", "depth": "45", "height": "45"}]  # fmt: skip
    theirs = [{"name": "Bed", "width": "193", "depth": "210", "height": "110"}, {"name": "Side table", "width": "50", "depth": "40", "height": "55"}]
    assert pieces.back_to(ours, theirs) == {"nightstand": "side table"}
    assert pieces.back_to(theirs, theirs) == {}


def test_another_size_of_a_set_has_a_main_piece_of_that_size(client, A, sofas, s):  # noqa: F811
    new = edits.copy(s, sofas, {"variant_label": "Small", "size": {"width": "160", "depth": "85", "height": "80"}, "product_url": "https://shop.test/x"}, "me")
    s.commit()
    row = store_row(new)
    assert (row["width_cm"], row["depth_cm"]) == (160, 85)
    assert [str(c["width"]).rstrip("0").rstrip(".") for c in row["components"]] == ["160", "90"]


def test_a_new_set_has_the_size_of_its_main_piece_whatever_was_typed(client, A, more_categories, s):  # noqa: F811
    number = edits.add(s, {"title": "Our set", "retailer": "Habitt", "category": "sofa", "price": "1000", "price_date": "2026-12-01",
                           "size": {"width": "300", "depth": "100", "height": "90"}, "product_url": "https://shop.test/y", "components": [SOFA, SEAT]}, "me")  # fmt: skip
    s.commit()
    assert (store_row(number)["width_cm"], store_row(number)["depth_cm"]) == (200, 90)


# ------------------------------------------------------------------------------ room on the disk


def test_the_file_of_a_dressed_bed_without_its_bedding_is_kept(client, A, W, make_product, s):
    asset = s.get(Asset, uuid.UUID(approved_model(client, A, W, make_product())))
    bare = dress.bare_path(asset)
    get_storage().write(bare, b"glTF bare")
    asset.web_path, asset.bedding = dress.dressed_path(asset), {"colour": "#ffffff"}
    s.commit()
    assert bare in upkeep._needed(s)
    asset.web_path, asset.bedding = bare, None
    s.commit()
    assert bare in upkeep._needed(s)

