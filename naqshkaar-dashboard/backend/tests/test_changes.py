"""What people change: products, pieces, pictures, the bin, two people at once, tasks. Beside the store's data, always."""

import io
from decimal import Decimal

import pytest
from PIL import Image
from sqlalchemy import insert, select, text
from sqlalchemy.orm import Session

from conftest import _make_key
from helpers import box_glb, do_task, make_glb, queue
from naqshkaar_dashboard import lengths, scraper
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Activity, Asset, GenerationJob, ProductPicture, Task
from naqshkaar_dashboard.services import assets, bin, jobs, tasks
from naqshkaar_dashboard.storage import get_storage
from test_publish import approved_model, publish, supa  # noqa: F401 - a fixture


@pytest.fixture
def B(db) -> dict[str, str]:
    """A second person."""
    return {"X-API-Key": _make_key(db, "admin", "Faiq")}


@pytest.fixture
def more_categories(db):
    with db.begin() as conn:
        for n, slug in enumerate(("bed_king", "nightstand"), 2):
            conn.execute(insert(scraper.categories).values(id=n, name=slug, slug=slug, placement_type="floor"))


def get(client, A, product_id):
    answer = client.get(f"/api/products/{product_id}", headers=A)
    assert answer.status_code == 200, answer.text
    return answer.json()


def change(client, who, product_id, version, expect=200, reset=(), **changes):
    answer = client.patch(f"/api/products/{product_id}", headers=who, json={"version": version, "changes": changes, "reset": list(reset)})
    assert answer.status_code == expect, answer.text
    return answer.json()


def store_row(product_id):
    with get_engine().connect() as conn:
        return conn.execute(select(scraper.products).where(scraper.products.c.id == product_id)).mappings().one()


# ---------------------------------------------------------------- lengths


@pytest.mark.parametrize(("text_", "cm"), [
    ("188", "188.0"), ("188 cm", "188.0"), ("1.88 m", "188.0"), ("1880mm", "188.0"), ("74 in", "188.0"), ('74"', "188.0"),
    ("6'2\"", "188.0"), ("6 ft 2 in", "188.0"), ("6 ft", "182.9"), ("6' 2 1/2\"", "189.2"), ("74 1/2 in", "189.2"),
    ("۱۸۸", "188.0"), ("0.1", "0.1"), ("10 m", "1000.0"),
])  # fmt: skip
def test_a_length_is_read_as_people_write_it(text_, cm):
    assert lengths.to_cm(text_) == Decimal(cm)


@pytest.mark.parametrize("text_", ["", "wide", "6 feet tall", "-5", "0", "0.01", "1001 cm", "6'2/0\"", "1e3", "188 cm 5"])
def test_what_is_no_length_is_refused(text_):
    with pytest.raises(ValueError):
        lengths.to_cm(text_)


# ---------------------------------------------------------------- beside the store's data


def test_a_change_never_touches_the_stores_row_and_every_page_shows_it(client, A, make_product, db):
    product = make_product(title="Billy Sofa")["id"]
    before = dict(store_row(product))
    assert get(client, A, product)["edits"]["version"] == 0
    done = change(client, A, product, 0, title="Billy Sofa, 2 seats", price="45,999", price_date="2026-12-01",
                  size={"width": "6'2\"", "depth": "90 cm", "height": "32 in"}, color="", material="Oak")  # fmt: skip
    assert done["version"] == 1 and set(done["changed"]) == {"title", "price", "size", "color", "material"}
    assert done["changed"]["title"]["store"] == "Billy Sofa" and done["changed"]["title"]["by"] == "test admin"
    assert dict(store_row(product)) == before  # the store's truth stays the store's
    shown = get(client, A, product)
    assert (shown["title"], shown["price"], shown["material"]) == ("Billy Sofa, 2 seats", 45999.0, "Oak")
    assert shown["dimensions"] == {"width_cm": 188.0, "depth_cm": 90.0, "height_cm": 81.3, "source": "manual", "confidence": "high"}
    [listed] = client.get("/api/products?search=2 seats", headers=A).json()["items"]
    assert listed["id"] == product and listed["edited"]
    job = queue(client, A, {"id": product, "image_ids": [i["id"] for i in shown["images"]][:1]})
    assert job["target_dimensions_cm"]["width"] == 188.0  # jobs too


def test_back_to_the_stores_value_field_by_field(client, A, make_product):
    product = make_product(title="Billy Sofa", width=100)["id"]
    change(client, A, product, 0, title="Mine", size={"width": "2 m", "depth": "1 m", "height": "1 m"})
    done = change(client, A, product, 1, reset=["size"])
    assert set(done["changed"]) == {"title"}
    shown = get(client, A, product)
    assert shown["dimensions"]["width_cm"] == 100 and shown["dimensions"]["source"] == "scraped_spec" and shown["title"] == "Mine"


def test_a_later_change_by_the_store_is_shown_next_to_the_persons(client, A, make_product, db):
    product = make_product()["id"]
    change(client, A, product, 0, price="900")
    assert get(client, A, product)["edits"]["changed"]["price"]["store_changed"] is False
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET price = 1200 WHERE id = :i"), {"i": product})
    price = get(client, A, product)["edits"]["changed"]["price"]
    assert (price["store_then"], price["store"], price["store_changed"]) == ("1000.00", "1200.00", True)
    assert get(client, A, product)["price"] == 900.0  # the person's stays until they say otherwise


def test_the_questions_a_change_answers_disappear_and_others_stay(client, A, make_product, db, more_categories):
    product = make_product()["id"]
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET needs_review = true, review_reasons = "
                          "'{dimension_implausible:height,category_conflict:bed_king,something_new}' WHERE id = :i"), {"i": product})  # fmt: skip
    change(client, A, product, 0, size={"width": 100, "depth": 100, "height": 100})
    assert get(client, A, product)["review_reasons"] == ["category_conflict:bed_king", "something_new"]
    done = client.post(f"/api/products/{product}/accept-reason", headers=A, json={"version": 1, "reason": "category_conflict:bed_king"})
    assert done.status_code == 200 and get(client, A, product)["review_reasons"] == ["something_new"]
    refused = client.post(f"/api/products/{product}/accept-reason", headers=A, json={"version": 2, "reason": "dimension_implausible:height"})
    assert refused.status_code == 409  # settled by the size already
    assert client.get("/api/products?held=category", headers=A).json()["total"] == 0


@pytest.mark.parametrize(("field", "value", "words"), [
    ("title", "  ", "empty"), ("price", "0", "more than 0"), ("price", "12.345", "two decimals"), ("price", 12.5, "as text"),
    ("price", "free", "not a number"), ("size", {"width": "1 m", "depth": "1 m"}, "height is missing"),
    ("size", {"width": "wide", "depth": "1 m", "height": "1 m"}, "Width"), ("category", "spaceship", "no category"),
    ("product_url", "http://shop.test/x", "https://"), ("product_url", "https://user:pw@shop.test/x", "https://"),
    ("product_url", "javascript:alert(1)", "https://"), ("title", "x" * 201, "At most 200"), ("in_stock", "yes", "yes or no"),
    ("components", [{"name": "Bed", "category": "sofa", "quantity": 1}], "One piece is no set"),
    ("components", [{"name": "Bed", "category": "nope", "quantity": 1}] * 2, "category"), ("model_status", "verified", "cannot be changed"),
])  # fmt: skip
def test_what_is_not_right_is_refused_field_by_field_and_nothing_is_saved(client, A, make_product, field, value, words):
    product = make_product()["id"]
    answer = client.patch(f"/api/products/{product}", headers=A, json={"version": 0, "changes": {"color": "Red", field: value}})
    assert answer.status_code == 422 and words in answer.json()["detail"]["message"] and answer.json()["detail"]["field"] == field
    assert get(client, A, product)["edits"]["changed"] == {} and get(client, A, product)["color"] is None


def test_a_price_from_the_future_is_refused(client, A, make_product):
    product = make_product()["id"]
    assert "still to come" in change(client, A, product, 0, expect=422, price="10", price_date="2999-01-01")["detail"]["message"]


def test_two_people_at_once_nothing_is_written_over(client, A, B, make_product):
    product = make_product()["id"]
    change(client, B, product, 0, title="Faiq's title")
    refused = change(client, A, product, 0, expect=409, title="My title")
    assert "Changed by Faiq just now" in refused["detail"]
    assert get(client, A, product)["title"] == "Faiq's title"
    change(client, A, product, 1, title="My title")  # after loading it again


def test_everything_is_in_the_history_with_before_and_after(client, A, make_product):
    product = make_product(title="Billy")["id"]
    change(client, A, product, 0, title="Milly")
    [entry] = client.get(f"/api/products/{product}/history", headers=A).json()["items"]
    assert (entry["who"], entry["what"], entry["before"], entry["after"]) == (
        "test admin", "product_changed", {"title": "Billy"}, {"title": "Milly"})  # fmt: skip


# ---------------------------------------------------------------- products added by hand


NEW = {"title": "Hand Made Bench", "retailer": "Chiniot Art", "category": "sofa", "price": "12500", "price_date": "2026-12-20",
       "size": {"width": "4 ft", "depth": "18 in", "height": "45 cm"}, "color": "Walnut", "material": "Sheesham",
       "product_url": "https://chiniotart.test/bench"}  # fmt: skip


def test_a_product_added_by_hand_is_a_row_of_our_own_store_and_reaches_the_app(client, A, W, make_product, supa, db):  # noqa: F811
    answer = client.post("/api/products", headers=A, json=NEW)
    assert answer.status_code == 201, answer.text
    product = answer.json()["id"]
    row = store_row(product)
    with db.connect() as conn:
        assert conn.execute(text("SELECT slug, name FROM public.stores WHERE id = :i"), {"i": row["store_id"]}).one() == ("own", "Added by us")
    shown = get(client, A, product)
    assert shown["own"] and shown["retailer"] == "Chiniot Art" and shown["dimensions"]["width_cm"] == 121.9
    assert shown["edits"]["buy_link"]["shown"] is False and "Buy link coming soon" in shown["edits"]["buy_link"]["why"]
    buffer = io.BytesIO()
    Image.new("RGB", (900, 700), (120, 80, 50)).save(buffer, "JPEG")
    client.post(f"/api/products/{product}/pictures", headers=A, files={"file": ("bench.jpg", buffer.getvalue())})
    model = client.post(f"/api/products/{product}/model", headers=A, files={"file": ("bench.glb", box_glb((1.219, 0.45, 0.457)))})
    assert model.status_code == 201 and model.json()["uploaded_by"] == "test admin"
    assets.check_pending(get_engine(), get_storage())
    done = client.post(f"/api/assets/{model.json()['id']}/review", headers=A, json={"decision": "approve", "front_ok": True, "notes_ok": True})
    assert done.status_code == 200, done.text
    result = publish(client, A, product)
    assert result["status"] == "published", result
    [sent] = supa.rows
    assert (sent["retailer"], sent["price"], sent["name"], sent["width"]) == ("Chiniot Art", "12500.00", "Hand Made Bench", "121.9")
    assert sent["price_checked_at"].startswith("2026-12-20") and sent["product_url"] == NEW["product_url"]
    # changing it changes its own row: there is no store's value beside it
    change(client, A, product, 1, title="Bench", retailer="Chiniot Arts")
    assert store_row(product)["title"] == "Bench" and get(client, A, product)["retailer"] == "Chiniot Arts"
    assert change(client, A, product, 2, expect=422, reset=["title"])["detail"]["field"] == "title"


def test_a_product_without_a_link_can_be_saved_but_not_published(client, A):
    product = client.post("/api/products", headers=A, json={**NEW, "product_url": ""}).json()["id"]
    assert client.get("/api/products?held=link", headers=A).json()["items"][0]["id"] == product
    assert "no link" in publish(client, A, product)["message"]


def test_another_colour_is_a_copy_in_the_same_line(client, A, make_product, db):
    product = make_product(title="Billy Sofa")["id"]
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET line_id = 'habitt:9', color = 'Red' WHERE id = :i"), {"i": product})
    assert client.post(f"/api/products/{product}/copy", headers=A, json={}).status_code == 422  # what sets it apart?
    new = client.post(f"/api/products/{product}/copy", headers=A, json={"variant_label": "Blue"}).json()["id"]
    shown = get(client, A, new)
    assert (shown["line_id"], shown["variant_label"], shown["color"], shown["own"]) == ("habitt:9", "Blue", "Blue", True)
    assert shown["retailer"] == "Habitt" and shown["dimensions"]["width_cm"] == 119.4 and shown["images"] == []


# ---------------------------------------------------------------- pictures a person brings


def jpg(size=(800, 600), colour=(150, 40, 40), **kw) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, "JPEG", **kw)
    return buffer.getvalue()


def send_picture(client, A, product, data, name="front.jpg"):
    return client.post(f"/api/products/{product}/pictures", headers=A, files={"file": (name, data)})


def test_an_uploaded_picture_keeps_its_pixels_and_nothing_else(client, A, make_product):
    product = make_product(pictures=())["id"]
    exif = Image.Exif()
    exif[0x010F] = "SecretCamera"
    exif[0x0112] = 6
    answer = send_picture(client, A, product, jpg(exif=exif, comment=b"made at home"), "C:\\Users\\me\\..\\sofa.jpg")
    assert answer.status_code == 201, answer.text
    picture = answer.json()
    assert picture["file_name"] == "sofa.jpg" and picture["mark"] == "main" and (picture["width_px"], picture["height_px"]) == (600, 800)
    kept = client.get(picture["original_url"], headers=A).content
    assert b"SecretCamera" not in kept and b"made at home" not in kept and b"Exif" not in kept
    with Session(get_engine()) as s:
        path = s.get(ProductPicture, picture["id"]).stored_path
    assert path.startswith("pictures/up-") and "sofa" not in path


@pytest.mark.parametrize(("data", "name", "status"), [
    (b"<svg onload=alert(1)>", "x.jpg", 422), (b"GIF89a" + b"\0" * 40, "x.png", 422), (make_glb(), "x.webp", 422),
    (jpg((100, 100)), "small.jpg", 422),
])  # fmt: skip
def test_a_picture_is_known_by_its_content_not_by_its_name(client, A, make_product, data, name, status):
    assert send_picture(client, A, make_product()["id"], data, name).status_code == status


def test_a_picture_with_too_many_pixels_is_refused_before_it_is_opened(client, A, make_product, monkeypatch):
    from naqshkaar_dashboard.services import uploads

    monkeypatch.setattr(uploads, "MOST_PIXELS", 100_000)
    assert send_picture(client, A, make_product()["id"], jpg()).status_code == 413


def test_uploads_need_an_admin_key(client, W, make_product):
    product = make_product()["id"]
    for path in (f"/api/products/{product}/pictures", f"/api/products/{product}/model"):
        assert client.post(path, files={"file": ("a.jpg", jpg())}).status_code == 401
        assert client.post(path, headers=W, files={"file": ("a.jpg", jpg())}).status_code == 403


def test_main_other_side_not_this_and_the_order(client, A, make_product):
    product = make_product(pictures=())["id"]
    a, b, c = (send_picture(client, A, product, jpg(colour=colour)).json()["id"] for colour in ((150, 0, 0), (0, 150, 0), (0, 0, 150)))
    mark = lambda i, m: client.post(f"/api/pictures/{i}/mark", headers=A, json={"mark": m}).json()  # noqa: E731
    shown = {p["id"]: p["mark"] for p in mark(b, "main")}
    assert shown == {a: None, b: "main", c: None}
    assert {p["id"]: p["mark"] for p in mark(c, "side")}[c] == "side"
    after = {p["id"]: p["mark"] for p in mark(b, "not_this")}  # the main one was wrong: another takes its place
    assert after[b] == "not_this" and "main" in (after[a], after[c])
    assert client.post(f"/api/products/{product}/pictures/order", headers=A, json={"picture_ids": [c, a]}).status_code == 409
    ordered = client.post(f"/api/products/{product}/pictures/order", headers=A, json={"picture_ids": [c, a, b]}).json()
    assert {p["id"]: p["position"] for p in ordered} == {c: 0, a: 1, b: 2}


def test_a_mask_made_from_an_older_outline_is_refused(client, A, B, make_product):
    product = make_product(pictures=())["id"]
    picture = send_picture(client, A, product, jpg()).json()
    do_task(client, A, client.post(f"/api/pictures/{picture['id']}/cut-out", headers=A).json()["id"])
    [seen] = client.get(f"/api/products/{product}/pictures", headers=A).json()
    outline = io.BytesIO()
    Image.new("L", (800, 600), 255).save(outline, "PNG")
    url = f"/api/pictures/{picture['id']}/mask?base={seen['mask_version']}"
    assert client.put(url, headers=B, files={"file": ("m.png", outline.getvalue())}).status_code == 200
    late = client.put(url, headers=A, files={"file": ("m.png", outline.getvalue())})
    assert late.status_code == 409 and "Changed by Faiq" in late.json()["detail"]


# ---------------------------------------------------------------- models a person brings


@pytest.mark.parametrize(("data", "words"), [
    (b"not a model", "not a GLB"), (make_glb(), "no 3D shape"),
    (make_glb({"asset": {"version": "2.0"}, "meshes": [{}], "images": [{"uri": "https://evil.test/a.png"}]}), "needs other files"),
    (make_glb({"asset": {"version": "2.0"}, "meshes": [{}], "buffers": [{"uri": "../../secret.bin", "byteLength": 4}]}), "needs other files"),
])  # fmt: skip
def test_a_model_file_is_read_before_it_is_kept(client, A, make_product, data, words):
    answer = client.post(f"/api/products/{make_product()['id']}/model", headers=A, files={"file": ("a.glb", data)})
    assert answer.status_code == 422 and words in answer.json()["detail"]
    assert not list((get_storage().root).rglob("*.glb"))


# ---------------------------------------------------------------- the bin


def put_in_bin(client, A, kind, ref, expect=200, **more):
    answer = client.post("/api/bin", headers=A, json={"kind": kind, "ref": str(ref), **more})
    assert answer.status_code == expect, answer.text
    return answer.json()


def test_a_binned_product_is_nowhere_and_comes_back_as_it_was(client, A, W, make_product):
    product = make_product(title="Billy")
    queue(client, A, product)
    put_in_bin(client, A, "product", product["id"])
    assert client.get("/api/products", headers=A).json()["total"] == 0
    assert client.get("/api/flow?all=true", headers=A).json()["items"] == []
    [item] = client.get("/api/bin", headers=A).json()["items"]
    assert (item["kind"], item["title"], item["deleted_by"]) == ("product", "Billy", "test admin")
    [job] = client.get("/api/jobs", headers=A).json()["items"]
    assert job["status"] == "cancelled"  # no GPU time for something in the bin
    client.post("/api/bin/back", headers=A, json={"kind": "product", "ref": str(product["id"])})
    assert client.get("/api/products", headers=A).json()["total"] == 1


def test_a_binned_model_and_picture_are_not_used_and_go_with_their_files(client, A, W, make_product):
    product = make_product(pictures=())["id"]
    picture = send_picture(client, A, product, jpg()).json()["id"]
    asset = approved_model(client, A, W, {"id": make_product()["id"], "image_ids": []} | make_product())
    put_in_bin(client, A, "model", asset)
    assert client.get(f"/api/assets/{asset}", headers=A).status_code == 404
    assert client.get(f"/api/assets/{asset}/file", headers=A).status_code == 404
    put_in_bin(client, A, "picture", picture)
    assert client.get(f"/api/products/{product}/pictures", headers=A).json() == []
    assert client.post("/api/bin/for-good", headers=A, json={"kind": "model", "ref": asset}).json()["files"] >= 3
    assert client.post("/api/bin/for-good", headers=A, json={"kind": "picture", "ref": str(picture)}).json()["files"] == 1
    root = get_storage().root
    assert not list((root / "assets").glob(f"{asset}*")) and not list((root / "pictures").glob("up-*"))
    assert client.get("/api/bin", headers=A).json()["items"] == []


def test_a_file_two_products_share_stays_when_one_goes(client, A, make_product):
    one, two = make_product(pictures=("a.jpg",)), make_product(pictures=("a.jpg",))
    for p in (one, two):
        queue(client, A, p)
    with Session(get_engine()) as s:
        a, b = s.scalars(select(ProductPicture).order_by(ProductPicture.id)).all()
        assert a.stored_path == b.stored_path
        path, first = a.stored_path, a.id
    put_in_bin(client, A, "picture", first)
    client.post("/api/bin/for-good", headers=A, json={"kind": "picture", "ref": str(first)})
    assert get_storage().exists(path)


def test_what_is_live_is_taken_off_the_app_first(client, A, W, make_product, supa):  # noqa: F811
    product = make_product()
    asset = approved_model(client, A, W, product)
    publish(client, A, product["id"])
    assert "in the app now" in put_in_bin(client, A, "model", asset, expect=409)["detail"]
    put_in_bin(client, A, "product", product["id"], take_off=True)  # one button does both
    assert supa.rows == [] and supa.files == {}


def test_an_added_product_goes_completely_and_a_stores_product_is_never_offered_again(client, A, make_product, db):
    own = client.post("/api/products", headers=A, json=NEW).json()["id"]
    scraped = make_product()["id"]
    for product in (own, scraped):
        assert client.post("/api/bin/for-good", headers=A, json={"kind": "product", "ref": str(product)}).status_code == 409
        put_in_bin(client, A, "product", product)
        assert client.post("/api/bin/for-good", headers=A, json={"kind": "product", "ref": str(product)}).status_code == 200
    with db.connect() as conn:
        assert conn.execute(text("SELECT id FROM public.products")).scalars().all() == [scraped]  # the scraper's row stays
    assert client.get("/api/products", headers=A).json()["total"] == 0 and client.get("/api/bin", headers=A).json()["items"] == []
    assert client.post("/api/bin/back", headers=A, json={"kind": "product", "ref": str(scraped)}).status_code == 409


def test_after_thirty_days_it_goes_by_itself_and_not_before(client, A, make_product, db):
    product = make_product(pictures=())["id"]
    old, young = (send_picture(client, A, product, jpg(colour=c)).json()["id"] for c in ((9, 9, 9), (99, 9, 9)))
    for i in (old, young):
        put_in_bin(client, A, "picture", i)
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.product_pictures SET deleted_at = now() - interval '31 days' WHERE id = :i"), {"i": old})
    with Session(get_engine()) as s:
        assert bin.sweep(s, get_storage()) == 1
    assert [i["ref"] for i in client.get("/api/bin", headers=A).json()["items"]] == [str(young)]


# ---------------------------------------------------------------- tasks


@pytest.fixture
def counting():
    """A task that writes down each item it does, in the item's own transaction."""

    def work(run):
        for item in run.left(run.params["items"]):
            run.say(f"item {item}", len(run._finished), len(run.params["items"]))
            with run.item(item) as db:
                db.add(Activity(who="task", what="setting", ref=str(item)))
                if item == run.params.get("crash"):
                    db.flush()
                    raise KeyboardInterrupt  # the server is stopped in the middle of this item
        return "all of it"

    tasks.HANDLERS["counting"] = work
    yield
    del tasks.HANDLERS["counting"]


def add_task(**params) -> int:
    with Session(get_engine()) as s:
        task = tasks.add(s, "counting", "Count", params, "me", key="count")
        s.commit()
        return task.id


def written():
    with Session(get_engine()) as s:
        return sorted(s.scalars(select(Activity.ref).where(Activity.who == "task")))


def test_a_task_stopped_in_the_middle_goes_on_and_does_nothing_twice(client, A, counting):
    task_id = add_task(items=[1, 2, 3, 4], crash=3)
    with pytest.raises(KeyboardInterrupt):
        tasks.run_next(get_engine(), get_storage())
    assert written() == ["1", "2"]  # item 3 was not finished, so nothing of it was kept
    with Session(get_engine()) as s:
        assert s.get(Task, task_id).status == "running"
        s.get(Task, task_id).params = {"items": [1, 2, 3, 4]}
        assert tasks.recover(s) == 1  # the server starts again
        s.commit()
    assert do_task(client, A, task_id)["message"] == "all of it"
    assert written() == ["1", "2", "3", "4"]


def test_cancel_stops_after_the_item_and_again_goes_on(client, A, counting, monkeypatch):
    task_id = add_task(items=[1, 2, 3])
    said = []
    real = tasks.Run.say

    def say(self, message, *a):
        said.append(message)
        if message == "item 2":
            client.post(f"/api/tasks/{task_id}/cancel", headers=A)
        real(self, message, *a)

    monkeypatch.setattr(tasks.Run, "say", say)
    tasks.run_next(get_engine(), get_storage())
    assert client.get(f"/api/tasks/{task_id}", headers=A).json()["status"] == "cancelled" and written() == ["1"]
    assert client.post(f"/api/tasks/{task_id}/cancel", headers=A).status_code == 409
    monkeypatch.setattr(tasks.Run, "say", real)
    assert client.post(f"/api/tasks/{task_id}/again", headers=A).status_code == 201
    do_task(client, A, task_id)
    assert written() == ["1", "2", "3"]


def test_the_same_work_asked_for_twice_is_one_task_and_only_one_runs_at_a_time(counting, db):
    assert add_task(items=[1]) == add_task(items=[1])
    with Session(db) as one, Session(db) as two:
        first = one.scalar(select(Task).where(Task.status == "queued").with_for_update(skip_locked=True))
        assert first is not None
        assert two.scalar(select(Task).where(Task.status == "queued").with_for_update(skip_locked=True)) is None


def test_the_servers_own_runner_picks_tasks_up(counting, env):
    import time

    task_id = add_task(items=[1, 2])
    runner = tasks.Runner(get_engine(), get_storage(), interval=0.05)
    runner.start()
    try:
        for _ in range(100):
            with Session(get_engine()) as s:
                if s.get(Task, task_id).status == "done":
                    break
            time.sleep(0.05)
    finally:
        runner.stopping.set()
        runner.join(5)
    assert written() == ["1", "2"]


# ---------------------------------------------------------------- many at once, jobs, settings, keys, room


def test_many_products_get_a_category_and_a_place_on_the_list(client, A, make_product, more_categories):
    ids = [make_product()["id"] for _ in range(3)]
    many = lambda **b: client.post("/api/products/bulk", headers=A, json={"product_ids": ids, **b})  # noqa: E731
    assert many(action="category", category="bed_king").json() == {"changed": 3}
    assert client.get("/api/products?category=bed_king", headers=A).json()["total"] == 3
    assert many(action="category", category="nope").status_code == 422
    assert many(action="list_on").json() == {"changed": 3} and many(action="list_on").json() == {"changed": 0}
    assert client.get("/api/products?selected=true", headers=A).json()["total"] == 3
    assert many(action="list_off").json() == {"changed": 3}
    assert many(action="delete").status_code == 409  # deleting from the app has to be confirmed
    assert many(action="dance").status_code == 422


def test_many_models_are_asked_for_in_one_go(client, A, make_product):
    good, none = make_product()["id"], make_product(pictures=())["id"]
    answer = client.post("/api/products/bulk", headers=A, json={
        "product_ids": [good, none], "action": "make", "engine": "mock", "quality": "fast", "candidates": 1}).json()  # fmt: skip
    task = do_task(client, A, answer["task"]["id"])
    assert task["result"] == {"done": 1, "of": 2} and "no picture" in task["error"]
    with Session(get_engine()) as s:
        [job] = s.scalars(select(GenerationJob)).all()
        assert job.product_id == good and job.candidates == 1 and job.params["quality"] == "fast" and job.params["rough_shapes"] == 4


def test_a_waiting_job_moves_to_the_front_and_the_time_comes_from_finished_jobs(client, A, W, make_product, db):
    first, second = (queue(client, A, make_product())["id"] for _ in range(2))
    assert client.post(f"/api/jobs/{second}/first", headers=A).status_code == 200
    from helpers import claim

    assert claim(client, W)["job_id"] == second
    assert client.post(f"/api/jobs/{second}/first", headers=A).status_code == 409
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.generation_jobs SET status = 'succeeded', started_at = now() - interval '300 seconds', "
                          "finished_at = now() WHERE id = :i"), {"i": second})  # fmt: skip
    assert client.get("/api/job-times", headers=A).json()["items"] == [{"engine": "mock", "quality": "normal", "jobs": 1, "seconds": 300}]
    put_in_bin(client, A, "job", first)
    assert client.get("/api/jobs", headers=A).json()["total"] == 1


def test_a_key_is_shown_once_and_nobody_locks_themselves_out(client, A):
    made = client.post("/api/keys", headers=A, json={"name": "Lab PC", "scope": "worker"}).json()
    assert made["key"].startswith("nqk_")
    listed = client.get("/api/keys", headers=A)
    assert made["key"] not in listed.text and made["key"] not in client.get("/api/history", headers=A).text
    mine = next(k for k in listed.json()["items"] if k["this_one"])
    assert client.post(f"/api/keys/{mine['id']}/revoke", headers=A).status_code == 409
    assert client.post(f"/api/keys/{made['id']}/revoke", headers=A).status_code == 200
    assert client.post("/api/worker/hello", headers={"X-API-Key": made["key"]}, json={"worker_id": "x"}).status_code == 401
    assert client.post("/api/keys", headers=A, json={"name": "x", "scope": "root"}).status_code == 422


def test_settings_are_checked_and_remembered(client, A, tmp_path):
    put = lambda name, value: client.put(f"/api/settings/{name}", headers=A, json={"value": value})  # noqa: E731
    presets = client.get("/api/settings", headers=A).json()["presets"]
    presets["fast"]["params"]["rough_shapes"] = 2
    assert put("presets", presets).status_code == 200
    assert client.get("/api/settings", headers=A).json()["presets"]["fast"]["params"]["rough_shapes"] == 2
    presets["fast"]["params"]["run"] = "rm -rf /"
    assert put("presets", presets).status_code == 422
    assert put("scraper_folder", str(tmp_path)).status_code == 422  # there is no scraper there
    assert put("prices_every_day", {"on": True, "at": "25:00", "stores": ["habitt"]}).status_code == 422
    assert put("prices_every_day", {"on": True, "at": "03:15", "stores": ["habitt; rm"]}).status_code == 422
    assert put("prices_every_day", {"on": True, "at": "03:15", "stores": ["habitt"]}).status_code == 200
    assert put("service_key", "x").status_code == 404


def test_freeing_up_space_shows_first_and_takes_only_what_nobody_needs(client, A, W, make_product):
    import os
    import time

    asset = approved_model(client, A, W, make_product())
    storage = get_storage()
    storage.write("assets/nobody.glb", b"x" * 1000)
    storage.write("cutouts/fresh.png", b"y")  # perhaps work that is not saved yet
    old = time.time() - 7200
    for path in storage.root.rglob("*"):
        if path.is_file() and path.name != "fresh.png":
            os.utime(path, (old, old))
    before = client.get("/api/storage", headers=A).json()
    groups = {g["code"]: g for g in before["can_go"]}
    assert groups["orphans"]["some"] == ["assets/nobody.glb"] and storage.exists("assets/nobody.glb")
    assert client.post("/api/storage/free", headers=A, json={"codes": ["orphans"]}).json() == {"files": 1, "bytes": 1000}
    assert not storage.exists("assets/nobody.glb") and storage.exists("cutouts/fresh.png")
    with Session(get_engine()) as s:
        row = s.get(Asset, asset)
        assert all(storage.exists(p) for p in (row.glb_path, row.fit_path, row.web_path))


def test_the_first_page_counts_what_needs_a_person(client, A, W, make_product, supa, db):  # noqa: F811
    from test_publish import checked_model

    ready, waiting, sized = make_product(), make_product(), make_product()
    approved_model(client, A, W, ready)
    checked_model(client, A, W, waiting)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET needs_review = true, review_reasons = '{dimension_implausible:height}', "
                          "last_scraped_at = now() WHERE id = :i"), {"i": sized["id"]})  # fmt: skip
        conn.execute(text("UPDATE studio.assets SET web_version = '1.0.0' WHERE status = 'in_review'"))
    page = client.get("/api/home", headers=A).json()
    counts = {n["code"]: n["count"] for n in page["needs"]}
    assert counts == {"models": 1, "pictures": 0, "failed": 0, "light": 1, "backwards": 0, "ready": 1, "changed": 0, "sizes": 1}
    assert page["last_price_update"] and page["gpu"]["online"]
    publish(client, A, ready["id"])
    change(client, A, ready["id"], 0, title="Another name")
    counts = {n["code"]: n["count"] for n in client.get("/api/home", headers=A).json()["needs"]}
    assert (counts["ready"], counts["changed"]) == (0, 1)


def test_health_names_what_is_missing_and_no_secret(client, A, monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "")
    answer = client.get("/api/health/all", headers=A)
    items = {i["code"]: i for i in answer.json()["items"]}
    assert items["database"]["ok"] and not items["supabase"]["ok"] and items["disk"]["message"].endswith("GB free")
    assert "password" not in answer.text.lower() and "nq16" not in answer.text


def test_every_new_page_needs_an_admin(client, W):
    for path in ("/api/home", "/api/bin", "/api/history", "/api/settings", "/api/keys", "/api/storage", "/api/backups", "/api/tasks",
                 "/api/health/all", "/api/filters", "/api/job-times"):  # fmt: skip
        assert client.get(path).status_code == 401 and client.get(path, headers=W).status_code == 403, path


def test_jobs_service_still_reads_a_product_through_the_view(env, make_product):
    product = make_product(title="Seen")["id"]
    with Session(get_engine()) as s:
        assert jobs.get_product(s, product)["title"] == "Seen" and jobs.get_product(s, product)["store_slug"] == "habitt"
