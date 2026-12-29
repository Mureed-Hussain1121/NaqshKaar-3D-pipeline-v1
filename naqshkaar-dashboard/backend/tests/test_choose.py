"""Which picture a model may be made from, and which products get a place in the list."""

import io
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw
from sqlalchemy import text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset, ProductPicture
from naqshkaar_dashboard.services import assets, choose, flow, jobs, pictures, questions, sheet
from naqshkaar_dashboard.storage import get_storage
from test_pictures import FakeRemover, photo, prepare, shop  # noqa: F401 - a fixture
from test_publish import approved_model, supa  # noqa: F401 - a fixture
from test_publish import publish as publish_it

BED_SET = [
    {"name": "Bed", "category": "bed_king", "quantity": 1, "width": "190.0", "depth": "210.0", "height": "120.0"},
    {"name": "Side table", "category": "nightstand", "quantity": 2, "width": "50.0", "depth": "40.0", "height": "55.0"},
]


def change(db, product, **columns):
    sets = ", ".join(f"{k} = CAST(:{k} AS jsonb)" if k == "components" else f"{k} = :{k}" for k in columns)
    values = {k: json.dumps(v) if k == "components" else v for k, v in columns.items()}
    with db.begin() as conn:
        conn.execute(text(f"UPDATE public.products SET {sets} WHERE id = :id"), {**values, "id": product["id"]})


def mark(db, name, ai="named"):
    with db.begin() as conn:
        conn.execute(text("UPDATE public.product_images SET ai_mark = :m WHERE source_url LIKE :n"),
                     {"m": ai, "n": f"%{name}"})  # fmt: skip


def chosen(product) -> ProductPicture:
    with Session(get_engine()) as s:
        return pictures.chosen(s, product["id"])


def asks(product) -> list[str]:
    with Session(get_engine()) as s:
        picture = pictures.chosen(s, product["id"])
        return [q.code for q in questions.open_ones(questions.of(s, [picture])[picture.id])]


def queue_it(product, **extra):
    with Session(get_engine()) as s:
        job = jobs.create_picture_job(s, get_storage(), picture=pictures.chosen(s, product["id"]), engine_code="mock")
        s.commit()
        return job.id


# ---------------------------------------------------------------- sets


def notes_of_a_model(client, W) -> dict[str, str]:
    """The worker makes the waiting job; what is written on the model about its picture."""
    from test_protocol_v2 import GOOD, finish

    job = finish(client, W, GOOD)
    with Session(get_engine()) as s:
        asset = s.query(Asset).filter_by(job_id=job["job_id"]).one()
        assert asset.status == "in_review"
        return {n["code"]: n["message"] for n in assets.notes(asset) if n["code"].startswith("picture_")}


def test_a_set_is_made_and_the_question_stands_on_the_model(client, A, W, db, shop, make_product):  # noqa: F811
    product = make_product(title="King Bed & 2 Side Tables", pictures=("plain.jpg",))
    change(db, product, components=BED_SET)
    prepare(db, shop, product)
    answer = client.post(f"/api/products/{product['id']}/regenerate", headers=A, json={"engine": "mock"})
    assert answer.status_code == 201 and answer.json()["job_id"]
    assert "set of 3 pieces" in notes_of_a_model(client, W)["picture_set"]


def test_a_person_can_say_what_the_picture_or_the_size_of_a_set_covers(client, A, W, db, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    change(db, product, components=BED_SET)
    picture_id = prepare(db, shop, product)
    with Session(db) as s:
        step = flow.decide(flow.load(s, [product["id"]])[0])
    assert (step.who, step.todo) == ("dashboard", "queue")  # the question stops nothing
    path = f"/api/pictures/{picture_id}/accept"
    assert client.post(path, headers=A).status_code == 409  # "it is good" is no answer to this question
    done = client.post(path, headers=A, json={"set_answer": "whole_set"}).json()
    assert done["problems"] == [] and not done["asks_about_set"]
    assert queue_it(product) and "picture_set" not in notes_of_a_model(client, W)
    change(db, product, width_cm=122)  # they looked at another size
    assert asks(product) == ["set"]
    client.post(path, headers=A, json={"set_answer": "main_part"})
    assert asks(product) == []  # true of the picture, whatever the size is


def test_two_equal_chairs_are_a_set_and_one_sofa_with_one_part_is_not(db, shop, make_product):  # noqa: F811
    pair, single = make_product(pictures=("plain.jpg",)), make_product(pictures=("plain.jpg",))
    change(db, pair, components=[{"name": "Chair", "category": "chair", "quantity": 2}])
    change(db, single, components=[{"name": "Sofa", "category": "sofa", "quantity": 1}])
    prepare(db, shop, pair)
    prepare(db, shop, single)
    assert asks(pair) == ["set"] and asks(single) == []


def test_a_job_can_run_again_whatever_was_learned_about_the_product(db, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    prepare(db, shop, product)
    job_id = queue_it(product)
    change(db, product, components=BED_SET)  # the scraper learned that it is a set
    with Session(db) as s:
        job = s.get(jobs.GenerationJob, job_id)
        jobs.cancel_job(job)
        assert jobs.retry_job(s, get_storage(), job).status == "queued"


# ---------------------------------------------------------------- AI pictures


def test_an_ai_picture_is_never_chosen_while_a_real_one_exists(db, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain-ai.jpg", "small.jpg"))  # the main picture, large and plain
    mark(db, "plain-ai.jpg", "probable")
    prepare(db, shop, product)
    assert chosen(product).source_url.endswith("small.jpg") and asks(product) == []


@pytest.mark.parametrize("ai", ["named", "probable"])
def test_a_model_from_an_ai_picture_is_approved_only_when_it_is_exactly_this_product(client, A, W, db, shop, make_product, ai):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))  # it has no real photo
    mark(db, "plain.jpg", ai)
    prepare(db, shop, product)
    assert queue_it(product)
    assert "An AI" in notes_of_a_model(client, W)["picture_ai"]
    [item] = client.get("/api/review", headers=A).json()["items"]
    url = f"/api/assets/{item['candidates'][0]['id']}/review"
    body = {"decision": "approve", "front_ok": True, "notes_ok": True}
    refused = client.post(url, headers=A, json=body)
    assert refused.status_code == 409 and "exactly this product" in refused.json()["detail"]
    done = client.post(url, headers=A, json={**body, "product_ok": True}).json()
    assert done["status"] == "approved" and done["approved_with"]["exactly_this_product"] is True
    [shown] = client.get(f"/api/products/{product['id']}/pictures", headers=A).json()
    assert shown["ai_mark"] == ai and shown["problems"] == []  # answered for the picture too


def test_approving_with_notes_shows_them_once_and_keeps_who_did_it(client, A, W, make_product):
    from test_publish import checked_model

    asset_id = checked_model(client, A, W, make_product())
    url = f"/api/assets/{asset_id}/review"
    asked = client.post(url, headers=A, json={"decision": "approve", "front_ok": True})
    assert asked.status_code == 409 and asked.json()["detail"].startswith("Approve anyway?")
    done = client.post(url, headers=A, json={"decision": "approve", "front_ok": True, "notes_ok": True}).json()
    assert done["approved_with"]["by"] == "test admin" and done["approved_with"]["at"]
    assert "texture" in [n["code"] for n in done["approved_with"]["notes"]]


def test_a_corrected_outline_does_not_make_an_ai_picture_a_photo(client, A, db, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    mark(db, "plain.jpg")
    picture_id = prepare(db, shop, product)
    buffer = io.BytesIO()
    Image.new("L", (1200, 1000), 255).save(buffer, "PNG")
    answer = client.put(f"/api/pictures/{picture_id}/mask", headers=A, files={"file": ("m.png", buffer.getvalue())})
    assert answer.status_code == 200 and "An AI made" in answer.json()["problems"][0]


def test_a_file_that_names_its_ai_is_marked_after_the_download(db, make_product):
    import httpx

    buffer = io.BytesIO()
    photo().save(buffer, "PNG")
    note = b"...digitalSourceType/trainedAlgorithmicMedia..."
    server = httpx.MockTransport(lambda r: httpx.Response(200, content=buffer.getvalue() + note))
    product = make_product(pictures=("plain.jpg",))
    asking = pictures.PictureShop(httpx.Client(transport=server), 0.0)
    prepare(db, asking, product)
    assert chosen(product).ai_mark == "named"
    prepare(db, asking, product)  # the scraper, who sees only the name, does not take the mark away
    assert chosen(product).ai_mark == "named"


def test_the_published_photo_is_a_real_one_when_there_is_one(client, A, W, db, make_product, supa):  # noqa: F811
    product = make_product(pictures=("main.jpg", "alpha.png"))
    approved_model(client, A, W, product)
    first = publish_it(client, A, product["id"])
    mark(db, "main.jpg")
    with Session(db) as s:
        from naqshkaar_dashboard.services import publish

        photo_, url, why = publish.product_photo(s, product["id"])
        assert url.endswith("alpha.png") and photo_ is None and why is None
    again = publish_it(client, A, product["id"])
    assert again["status"] == "published" and again["thumbnail_path"] != first["thumbnail_path"]
    mark(db, "alpha.png")
    assert "An AI made all its pictures" in publish_it(client, A, product["id"])["message"]


# ---------------------------------------------------------------- the same picture twice


def two_of_a_line(db, shop, make_product, *, width=None, pictures_=("plain.jpg",)):  # noqa: F811
    one, two = make_product(pictures=pictures_), make_product(title="Anniston Sofa (2 Seater)", pictures=pictures_)
    for product in (one, two):
        change(db, product, line_id="habitt:1")
    if width:
        change(db, two, width_cm=width)
    with db.begin() as conn:  # one address on both pages
        conn.execute(text("UPDATE public.product_images SET source_url = 'https://shop.test/cdn/shop/files/plain.jpg?v=' || product_id"))
    for product in (one, two):
        prepare(db, shop, product)
    return one, two


@pytest.mark.parametrize("width", [200, None])  # two sizes; two colours of one size
def test_a_picture_two_sizes_or_colours_share_can_be_answered_for_one_of_them_only(client, A, db, shop, make_product, width):  # noqa: F811
    one, two = two_of_a_line(db, shop, make_product, width=width)
    assert asks(one) == asks(two) == ["shared"]
    assert queue_it(one)  # a question, not a reason to stop
    accept = lambda p: client.post(f"/api/pictures/{chosen(p).id}/accept", headers=A)  # noqa: E731
    assert accept(one).json()["problems"] == []
    refused = accept(two)  # it cannot show both
    assert refused.status_code == 409 and "Billy 2 Seater Sofa" in refused.json()["detail"]
    assert asks(two) == ["shared"]


def test_a_picture_of_its_own_comes_before_a_shared_one(db, shop, make_product):  # noqa: F811
    one, two = make_product(pictures=("plain.jpg", "plain2.jpg")), make_product(pictures=("plain.jpg",))
    for product in (one, two):
        change(db, product, line_id="habitt:1")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.product_images SET source_url = 'https://shop.test/plain.jpg' "
                          "WHERE source_url LIKE '%plain.jpg'"))  # fmt: skip
    prepare(db, shop, one)
    prepare(db, shop, two)
    # in this shop every plain picture is the same file, so the name alone decides nothing
    assert asks(one) == ["shared"]


def test_a_beds_picture_that_leads_the_page_of_its_set_may_show_the_tables(db, shop, make_product):  # noqa: F811
    bed, with_tables, twin = (make_product(pictures=("plain.jpg",)) for _ in range(3))
    change(db, with_tables, components=BED_SET)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.product_images SET source_url = 'https://shop.test/plain.jpg' WHERE product_id <> :i"),
                     {"i": twin["id"]})  # fmt: skip
    prepare(db, shop, bed)
    assert asks(bed) == ["shared"]
    with db.begin() as conn:  # further down on the set's page it is a picture of the bed
        conn.execute(text("UPDATE public.product_images SET position = 3 WHERE product_id = :i"), {"i": with_tables["id"]})
    assert asks(bed) == []


# ---------------------------------------------------------------- size and surroundings


def test_the_bar_is_for_the_best_usable_picture_not_for_the_main_one(db, shop, make_product):  # noqa: F811
    product = make_product(pictures=("small.jpg", "plain.jpg"))
    prepare(db, shop, product)
    picture = chosen(product)
    assert picture.source_url.endswith("plain.jpg") and pictures.problems(picture) == []
    picture.width_px = 999
    assert "small" in pictures.problems(picture)[0]
    picture.width_px = 1000
    assert pictures.problems(picture) == []


def test_small_and_ai_pictures_are_not_even_downloaded_when_a_large_real_one_is_listed(db, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain-ai.jpg", "small.jpg", "plain.jpg"))
    mark(db, "plain-ai.jpg")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.product_images SET width_px = 500, height_px = 400 WHERE source_url LIKE '%small.jpg'"))
        conn.execute(text("UPDATE public.product_images SET width_px = 1200, height_px = 1000 WHERE source_url LIKE '%plain%'"))
    with Session(db) as s:
        wanted = pictures.to_fetch(pictures.sync(s, product["id"]))
        assert [p.source_url.rsplit("/", 1)[-1] for p in wanted] == ["plain.jpg"]


def test_a_room_scene_waits_for_a_person_and_a_transparent_picture_counts_as_plain():
    noise = np.random.default_rng(0).integers(0, 255, (1000, 1200, 3), dtype=np.uint8)
    room = Image.fromarray(noise)
    assert cutout.judge(room)["plain"] < questions.PLAIN_ENOUGH
    see_through = room.convert("RGBA")
    alpha = Image.new("L", room.size, 0)
    ImageDraw.Draw(alpha).rectangle((300, 300, 900, 800), fill=255)
    see_through.putalpha(alpha)
    scores = cutout.judge(see_through)
    assert scores["plain"] == 1.0 and scores["whole"] == 1.0


# ---------------------------------------------------------------- the list


@pytest.fixture
def catalogue(db, make_product):
    """Adds a product with a finished, good picture (no download, no cut-out model)."""
    slugs = {"sofa": 1}

    def add(title, category, price, *, score=90.0, line=None, size=(120, 70, 80), look=None, **picture):
        if category not in slugs:
            slugs[category] = len(slugs) + 1
            with db.begin() as conn:
                conn.execute(text("INSERT INTO public.categories (id, name, slug, placement_type) VALUES (:i, :s, :s, 'floor')"),
                             {"i": slugs[category], "s": category})  # fmt: skip
        product = make_product(title=title, width=size[0], depth=size[1], height=size[2], pictures=("plain.jpg",))
        change(db, product, price=price, category_id=slugs[category], line_id=line, in_stock=True)
        seed = look if look is not None else product["id"]
        noise = np.random.default_rng(seed).integers(0, 255, (12, 12, 3), dtype=np.uint8)
        buffer = io.BytesIO()
        studio = Image.new("RGB", (1200, 1200), "white")
        studio.paste(Image.fromarray(noise).resize((800, 800), Image.Resampling.BILINEAR), (200, 200))
        studio.save(buffer, "PNG")
        path = f"pictures/{product['id']}"
        get_storage().write(path, buffer.getvalue())
        get_storage().write(f"cutouts/{product['id']}", buffer.getvalue())
        values = {"stored_path": path, "cutout_path": f"cutouts/{product['id']}", "sha256": f"{product['id']:064d}",
                  "width_px": 1200, "height_px": 1200, "scores": {"plain": 1.0}, "score": score, "cutout_meta": {}}  # fmt: skip
        with Session(db) as s:
            row = pictures.sync(s, product["id"])[0]
            row.chosen = True
            for k, v in {**values, **picture}.items():
                setattr(row, k, v)
            s.commit()
        return product["id"]

    return add


def offer(*groups):
    return [{"name": n, "count": c, "ids": ids, "at_least": a} for n, c, ids, a in groups]


def picked(db, groups):
    with Session(db) as s:
        choice = choose.pick(choose.load(s, get_storage(), groups))
        return choice, [c.id for c in choice.picked]


def test_the_same_model_gets_one_place_under_any_name(db, catalogue):
    mike = catalogue("Mike King Bed", "bed_king", 45000, score=99)
    catalogue("Mike King Bed with Headboard", "bed_king", 60000, score=98)  # the name and the size
    catalogue("Nora Bed (Red)", "bed_king", 50000, score=90, line="habitt:9", size=(180, 200, 90))
    catalogue("Nora Bed (Blue)", "bed_king", 50000, score=89, line="habitt:9", size=(200, 220, 100))  # the line
    catalogue("Vela Bed", "bed_king", 70000, score=80, size=(170, 200, 90), look=7)
    catalogue("Orla Bed", "bed_king", 70000, score=79, size=(190, 230, 120), look=7)  # the photo
    choice, ids = picked(db, offer(("Beds", 6, list(range(1, 7)), None)))
    names = sorted(c.title.split()[0] for c in choice.picked)
    assert mike in ids and names in (["Mike", "Nora", "Vela"], ["Mike", "Nora", "Orla"])
    assert "3 of 6 (3 short)" in choose.render(choice)  # fewer, and it says so


def test_a_group_gets_its_beds_that_are_no_king_beds_when_good_ones_exist(db, catalogue):
    kings = [catalogue(f"{n} King Bed", "bed_king", 1000 * i, score=99) for i, n in enumerate(("Ana", "Bea", "Cleo", "Dia"), 1)]
    single = catalogue("Emma Single Bed", "bed_single", 500, score=60)
    held = catalogue("Fay Single Bed", "bed_single", 600, score=60, width_px=900)
    rule = {"count": 2, "other_than": ["bed_king"]}
    _, ids = picked(db, offer(("Beds", 3, [*kings, single, held], rule)))
    assert single in ids and held not in ids and len(ids) == 3  # the small picture is not taken to fill the rule


def test_the_places_are_spread_over_the_prices(db, catalogue):
    prices = {catalogue(f"{name} Wardrobe", "wardrobe", price, score=score): price for name, price, score in
              [("Ana", 10, 50), ("Bea", 20, 51), ("Cleo", 30, 52), ("Dia", 40, 53), ("Emma", 50, 98), ("Fay", 60, 99)]}  # fmt: skip
    _, ids = picked(db, offer(("Wardrobes", 3, list(prices), None)))
    assert sorted(prices[i] for i in ids) == [20, 40, 60]


def test_every_calibration_kind_gets_a_place_before_better_pictures(db, catalogue):
    plain = [catalogue(f"{n} Sofa", "sofa", 100, score=99) for n in ("Ana", "Bea", "Cleo")]
    corner = catalogue("Dia L-Shape", "sofa_set_l_corner", 100, score=50)
    velvet = catalogue("Emma Velvet Sofa", "sofa", 100, score=50)
    choice, ids = picked(db, offer(("Sofas", 3, [*plain, corner, velvet], None)))
    assert {corner, velvet} < set(ids) and len(ids) == 3
    assert choice.kinds["L-shaped sofa"].id == corner and choice.kinds["king bed"] is None
    assert "king bed: none of the good products" in choose.render(choice)


def test_what_is_held_is_listed_with_its_reason(db, catalogue):
    good = catalogue("Ana Sofa", "sofa", 100)
    ai = catalogue("Bea Sofa", "sofa", 100, ai_mark="probable")
    drawn = catalogue("Cleo Sofa", "sofa", 100, scores={"plain": 1.0, "drawing": 1.0})
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET in_stock = false WHERE title = 'Ana Sofa'"))
    choice, ids = picked(db, offer(("Sofas", 3, [good, ai, drawn], None)))
    assert ids == []
    report = choose.render(choice)
    assert "Sold out" in report and "An AI probably made" in report and "drawing" in report


def test_a_picture_of_a_room_is_held_before_anything_is_cut_out(db, catalogue):
    room = catalogue("Ana Table", "side_table", 100, score=99, scores={"plain": 0.1}, cutout_path=None)
    good = catalogue("Bea Table", "side_table", 100, score=60, cutout_path=None)
    choice, ids = picked(db, offer(("Tables", 1, [room, good], None)))
    assert ids == [good] and choice.kinds["thin-legged table"] is None  # nothing says that it has thin legs


def test_an_office_environment_is_not_iron(db, catalogue):
    table = catalogue("Ana Table", "side_table", 100)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET description = 'For the office environment'"))
    choice, _ = picked(db, offer(("Tables", 1, [table], None)))
    assert choice.kinds["glass or metal table"] is None
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET description = 'On an iron frame'"))
    choice, _ = picked(db, offer(("Tables", 1, [table], None)))
    assert choice.kinds["glass or metal table"].id == table or choice.kinds["thin-legged table"].id == table


def test_what_a_person_saw_in_a_picture_keeps_the_product_out_and_is_in_the_report(db, catalogue):
    bed, other = catalogue("Ana Bed", "bed_single", 100, score=99), catalogue("Bea Bed", "bed_single", 100, score=60)
    seen = choose.read_left_out(f"# looked at today\n\n{bed} a side table is in the picture\n")
    with Session(db) as s:
        choice = choose.pick(choose.load(s, get_storage(), offer(("Beds", 1, [bed, other], None)), seen))
        assert [c.id for c in choice.picked] == [other]
        assert "Seen by eye: a side table is in the picture" in choose.render(choice)
    with pytest.raises(ValueError, match="Not an id and a reason"):
        choose.read_left_out("12")


def test_choosing_cuts_out_only_what_is_picked_and_goes_on_when_a_cutout_disappoints(db, catalogue):
    best = catalogue("Ana Wardrobe", "wardrobe", 100, score=99, cutout_path=None)
    second = catalogue("Bea Wardrobe", "wardrobe", 100, score=90, cutout_path=None)
    catalogue("Cleo Wardrobe", "wardrobe", 100, score=80, cutout_path=None)

    class CutsTheFirstOff(FakeRemover):
        def masks(self, paths):
            out = super().masks(paths)
            if self.calls == 1:  # it runs out of the picture
                ImageDraw.Draw(out[0]).rectangle((0, 200, 1199, 1000), fill=255)
            return out

    remover = CutsTheFirstOff()
    ids, report = choose.choose(get_engine(), get_storage(), remover, offer(("Wardrobes", 1, [1, 2, 3], None)))
    assert ids == [second] and remover.calls == 2 and best != second
    assert "runs out of the picture" in report


def test_only_the_scrapers_file_is_read():
    with pytest.raises(ValueError, match="catalogue targets"):
        choose.read_offer({"groups": []})
    group = {"name": "Beds", "count": 2, "at_least": None, "candidates": [{"id": 5, "title": "x"}]}
    assert choose.read_offer({"version": 1, "groups": [group]})[0]["ids"] == [5]


def test_the_contact_sheet_shows_every_product(db, catalogue, tmp_path):
    ids = [catalogue(f"{n} Sofa with a rather long name", "sofa", 100) for n in ("Ana", "Bea", "Cleo", "Dia", "Emma", "Fay", "Gia")]
    target = tmp_path / "out" / "sheet.pdf"
    with Session(db) as s:
        assert sheet.write(s, get_storage(), ids, target) == 2
        first, second = sheet.pages(s, get_storage(), ids)
    assert target.read_bytes().startswith(b"%PDF")
    ink = [int((np.asarray(p.convert("L")) < 250).sum()) for p in (first, second)]
    assert ink[0] > 4 * ink[1] > 0  # six products, then one
