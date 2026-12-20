"""Judging pictures, cut-outs, masks a person corrects, and asking the store politely."""

import io

import httpx
import numpy as np
import pytest
from PIL import Image, ImageDraw
from sqlalchemy import text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import cutout
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import ProductPicture
from naqshkaar_dashboard.services import pictures
from naqshkaar_dashboard.storage import get_storage


def photo(*, size=(1200, 1000), background=(255, 255, 255), box=(300, 300, 900, 800), extra=(), colour=(150, 40, 40)):
    img = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(img)
    draw.rectangle(box, fill=colour)
    for other in extra:
        draw.rectangle(other, fill=(40, 90, 40))
    return img


def mask_of(img: Image.Image, *boxes) -> Image.Image:
    mask = Image.new("L", img.size, 0)
    for box in boxes:
        ImageDraw.Draw(mask).rectangle(box, fill=255)
    return mask


def total(img, mask=None, **kw):
    return cutout.judge(img, mask, **kw)["total"]


# ---------------------------------------------------------------- judging


def test_one_whole_product_on_a_plain_background_beats_every_worse_picture():
    good = total(photo())
    room = photo()
    noise = np.random.default_rng(0).integers(0, 255, (1000, 1200, 3), dtype=np.uint8)
    busy = Image.blend(room, Image.fromarray(noise), 0.8)
    assert good > total(busy) + 20
    assert good > total(photo(extra=[(950, 300, 1150, 800)])) + 5  # a second thing beside it
    assert good > total(photo(box=(0, 300, 900, 800))) + 5  # cut off at the edge
    assert good > total(photo(size=(480, 400), box=(120, 120, 360, 320))) + 5  # few pixels


def test_a_view_from_the_corner_scores_above_one_from_straight_ahead():
    straight = mask_of(photo(), (300, 300, 900, 800))
    corner = Image.new("L", (1200, 1000), 0)
    ImageDraw.Draw(corner).polygon([(300, 300), (900, 300), (900, 700), (600, 800), (300, 700)], fill=255)
    hint = lambda m: cutout.three_quarter_hint(np.asarray(m.resize((512, 427))) > 127)  # noqa: E731
    assert hint(straight) == 0.0 and hint(corner) > 0.5


def test_a_drawing_with_measurements_is_worth_nothing():
    img = Image.new("RGB", (1200, 1000), "white")
    draw = ImageDraw.Draw(img)
    for i in range(6):
        draw.rectangle((200 + 20 * i, 200 + 20 * i, 1000 - 20 * i, 800 - 20 * i), outline=(30, 30, 30), width=2)
    assert cutout.judge(img)["drawing"] == 1.0 and total(img) == 0.0
    assert cutout.judge(photo())["drawing"] == 0.0


def with_sizes() -> Image.Image:
    img = photo()
    draw = ImageDraw.Draw(img)
    draw.line((300, 250, 900, 250), fill=(60, 60, 60), width=3)
    draw.line((960, 300, 960, 800), fill=(60, 60, 60), width=3)
    return img


def test_arrows_with_sizes_around_the_product_are_seen():
    assert cutout.judge(with_sizes())["measured"] == 1.0
    assert cutout.judge(photo())["measured"] == 0.0
    assert cutout.judge(photo(extra=[(950, 300, 1150, 800)]))["measured"] == 0.0  # a second thing is not a line


# ---------------------------------------------------------------- masks


def test_things_beside_the_product_are_left_out_and_a_big_one_asks_for_a_look():
    img = photo()
    mask = mask_of(img, (300, 300, 900, 800), (1000, 100, 1080, 180))
    clean, notes = cutout.clean_mask(mask, "sofa")
    assert clean.getpixel((600, 500)) == 255 and clean.getpixel((1040, 140)) == 0
    assert [(n["code"], n["look"]) for n in notes] == [("other_things_removed", False)]
    _, notes = cutout.clean_mask(mask_of(img, (300, 300, 700, 800), (800, 300, 1150, 800)), "armchair")
    assert notes[0]["code"] == "other_things_removed" and notes[0]["look"]


def test_the_pieces_of_a_set_all_stay():
    mask = mask_of(photo(), (100, 300, 500, 800), (700, 400, 1000, 800))
    clean, notes = cutout.clean_mask(mask, "sofa_set_3_2_1")
    assert clean.getpixel((200, 500)) == 255 and clean.getpixel((800, 600)) == 255 and notes == []
    clean, _ = cutout.clean_mask(mask, "sofa", is_set=True)
    assert clean.getpixel((800, 600)) == 255


def test_a_hole_in_a_wardrobe_is_glass_but_a_hole_in_a_table_is_air():
    mask = mask_of(photo(), (300, 100, 900, 900))
    ImageDraw.Draw(mask).rectangle((400, 200, 800, 800), fill=0)
    filled, notes = cutout.clean_mask(mask, "wardrobe")
    assert filled.getpixel((600, 500)) == 255 and [(n["code"], n["look"]) for n in notes] == [("holes_filled", True)]
    open_, notes = cutout.clean_mask(mask, "side_table")
    assert open_.getpixel((600, 500)) == 0 and notes == []


def test_a_product_cut_off_by_the_edge_and_an_empty_mask_ask_for_a_look():
    _, notes = cutout.clean_mask(mask_of(photo(), (0, 300, 900, 800)), "sofa")
    assert [(n["code"], n["look"]) for n in notes] == [("touches_the_edge", True)]
    _, notes = cutout.clean_mask(Image.new("L", (400, 300), 0), "sofa")
    assert notes == [{"code": "nothing_found", "look": True}]


def test_a_cutout_is_cropped_keeps_the_stores_colours_and_is_transparent_around():
    img = photo()
    out = Image.open(io.BytesIO(cutout.compose(img, mask_of(img, (300, 300, 900, 800)))))
    assert out.mode == "RGBA" and out.size == (661, 561)  # 601 x 501 and 5 % of the longer side all around
    assert out.getpixel((330, 280)) == (150, 40, 40, 255) and out.getpixel((2, 2))[3] == 0
    with pytest.raises(cutout.PictureError):
        cutout.compose(img, Image.new("L", img.size, 0))


# ---------------------------------------------------------------- asking the store


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def sleep(self, seconds):
        self.slept.append(round(seconds, 1))
        self.now += seconds


def shop_with(answers):
    clock = Clock()
    replies = iter(answers)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(next(replies), content=b"x")))
    return pictures.PictureShop(client, 3.0, sleep=clock.sleep, clock=lambda: clock.now), clock


def test_pictures_are_asked_for_one_at_a_time_three_seconds_apart(env):
    shop, clock = shop_with([200, 200, 200])
    for n in range(3):
        shop.get(f"https://cdn.shop.test/{n}.jpg")
    assert clock.slept == [3.0, 3.0]


def test_after_three_refusals_the_store_is_left_alone(env):
    shop, clock = shop_with([429, 200, 403, 429, 200])
    shop.get("https://shop.test/a.jpg")  # refused once, waited, then answered
    assert clock.slept == [60.0]
    with pytest.raises(pictures.StoreRefused):
        shop.get("https://shop.test/b.jpg")
    with pytest.raises(pictures.StoreRefused):
        shop.get("https://shop.test/c.jpg")  # nothing more is sent
    assert clock.slept == [60.0, 3.0, 120.0]


# ---------------------------------------------------------------- a product's pictures


class FakeRemover:
    name, licence = "test remover", "none"

    def __init__(self):
        self.calls = 0

    def masks(self, paths):
        self.calls += len(paths)
        out = []
        for path in paths:
            with Image.open(path) as img:
                mask = Image.new("L", img.size, 0)
                w, h = img.size
                ImageDraw.Draw(mask).rectangle((w * 0.2, h * 0.2, w * 0.8, h * 0.8), fill=255)
                out.append(mask)
        return out


@pytest.fixture
def shop(env):
    """The store's picture server: `plain*` is a good picture, anything else a small one."""
    calls = []

    def answer(request):
        calls.append(request.url.path)
        buffer = io.BytesIO()
        name = request.url.path.rsplit("/", 1)[-1]
        if name.startswith("gone"):
            return httpx.Response(404)
        if name.startswith("sizes"):
            with_sizes().save(buffer, "PNG")
            return httpx.Response(200, content=buffer.getvalue())
        (photo() if name.startswith("plain") else photo(size=(500, 400), box=(50, 50, 450, 350))).save(buffer, "PNG")
        return httpx.Response(200, content=buffer.getvalue())

    s = pictures.PictureShop(httpx.Client(transport=httpx.MockTransport(answer)), 0.0)
    s.calls = calls
    return s


def prepare(db, shop, product, remover=None):
    remover = remover or FakeRemover()
    with Session(db) as s:
        rows = pictures.sync(s, product["id"])
        for p in rows:
            pictures.fetch(s, get_storage(), shop, p)
        pictures.cut_out(s, get_storage(), remover, rows)
        best = pictures.preselect(s, product["id"])
        s.commit()
        return best.id if best else None


def test_the_best_picture_is_preselected_and_nothing_is_done_twice(db, shop, make_product):
    product, remover = make_product(pictures=("small.jpg", "plain.jpg", "gone.jpg")), FakeRemover()
    chosen = prepare(db, shop, product, remover)
    with Session(db) as s:
        rows = pictures.all_of(s, product["id"])
        assert rows[0].id == chosen and rows[0].source_url.endswith("plain.jpg") and rows[0].chosen_by is None
        assert rows[0].cutout_meta["made_by"] == "test remover" and rows[0].cutout_meta["licence"] == "none"
        assert "404" in next(r for r in rows if r.source_url.endswith("gone.jpg")).error
    calls = len(shop.calls)
    assert prepare(db, shop, product, remover) == chosen
    assert remover.calls == 2 and len(shop.calls) == calls + 1  # only the missing one is asked for again


def test_a_picture_with_sizes_drawn_on_it_is_taken_last_and_waits_for_a_person(db, shop, make_product):
    both = prepare(db, shop, make_product(pictures=("sizes.jpg", "plain.jpg")))
    only = prepare(db, shop, make_product(pictures=("sizes.jpg",)))
    with Session(db) as s:
        assert s.get(ProductPicture, both).source_url.endswith("plain.jpg")
        assert "Sizes seem to be drawn on the picture." in pictures.problems(s.get(ProductPicture, only))


def test_a_picture_judged_before_drawn_sizes_were_looked_for_is_looked_at_again(db, shop, make_product):
    picture = prepare(db, shop, make_product(pictures=("sizes.jpg",)))
    with Session(db) as s:
        row = s.get(ProductPicture, picture)
        row.scores = {k: v for k, v in row.scores.items() if k != "measured"}
        assert not pictures.fetch(s, get_storage(), shop, row) and row.scores["measured"] == 1.0


def test_a_picture_shared_by_several_products_is_cut_out_once(db, shop, make_product):
    remover = FakeRemover()
    for product in (make_product(pictures=("plain.jpg",)), make_product(pictures=("plain.jpg",))):
        assert prepare(db, shop, product, remover)
    assert remover.calls == 1


def test_a_persons_choice_stays_until_the_person_changes_it(client, A, db, shop, make_product):
    product = make_product(pictures=("small.jpg", "plain.jpg"))
    prepare(db, shop, product)
    listed = client.get(f"/api/products/{product['id']}/pictures", headers=A).json()
    other = next(p for p in listed if not p["chosen"])
    answer = client.post(f"/api/pictures/{other['id']}/choose", headers=A).json()
    assert answer["chosen"] and answer["chosen_by"] == "test admin"
    prepare(db, shop, product)
    listed = client.get(f"/api/products/{product['id']}/pictures", headers=A).json()
    assert [p["id"] for p in listed if p["chosen"]] == [other["id"]]


def test_a_picture_that_left_the_page_is_kept_but_never_preselected(db, shop, make_product):
    product = make_product(pictures=("plain.jpg", "small.jpg"))
    prepare(db, shop, product)
    with db.begin() as conn:
        conn.execute(text("DELETE FROM public.product_images WHERE source_url LIKE '%plain.jpg'"))
    prepare(db, shop, product)
    with Session(db) as s:
        rows = {p.source_url.rsplit("/", 1)[-1]: p for p in pictures.all_of(s, product["id"])}
        assert rows["small.jpg"].chosen and not rows["plain.jpg"].listed


def test_brush_and_erase_change_only_the_outline_never_the_colours(client, A, db, shop, make_product):
    product = make_product(pictures=("plain.jpg",))
    picture_id = prepare(db, shop, product)
    before = client.get(f"/api/pictures/{picture_id}/cutout", headers=A).content
    # the browser sends green pixels with its own transparency: only the transparency counts
    sent = Image.new("RGBA", (600, 500), (0, 255, 0, 0))
    ImageDraw.Draw(sent).rectangle((150, 150, 450, 400), fill=(0, 255, 0, 255))
    buffer = io.BytesIO()
    sent.save(buffer, "PNG")
    answer = client.put(f"/api/pictures/{picture_id}/mask", headers=A, files={"file": ("m.png", buffer.getvalue())})
    assert answer.status_code == 200 and answer.json()["edited_by"] == "test admin" and answer.json()["problems"] == []
    after = client.get(f"/api/pictures/{picture_id}/cutout", headers=A).content
    assert after != before
    img = Image.open(io.BytesIO(after))
    r, g, b, a = img.getpixel((img.width // 2, img.height // 2))
    assert (r, g, b, a) == (150, 40, 40, 255)


def test_a_mask_of_another_shape_or_an_empty_one_is_refused(client, A, db, shop, make_product):
    picture_id = prepare(db, shop, make_product(pictures=("plain.jpg",)))
    for img in (Image.new("L", (500, 500), 255), Image.new("L", (600, 500), 0)):
        buffer = io.BytesIO()
        img.save(buffer, "PNG")
        assert client.put(f"/api/pictures/{picture_id}/mask", headers=A,
                          files={"file": ("m.png", buffer.getvalue())}).status_code == 422  # fmt: skip
    assert client.put(f"/api/pictures/{picture_id}/mask", headers=A,
                      files={"file": ("m.png", b"not a picture")}).status_code == 422  # fmt: skip


def test_a_small_picture_waits_for_a_person_who_may_accept_it(client, A, db, shop, make_product):
    picture_id = prepare(db, shop, make_product(pictures=("small.jpg",)))
    with Session(db) as s:
        assert "small" in pictures.problems(s.get(ProductPicture, picture_id))[0]
    assert client.post(f"/api/pictures/{picture_id}/accept", headers=A).json()["problems"] == []


def test_the_cutout_model_is_named_with_its_licence_and_a_missing_one_says_what_to_do(env, tmp_path):
    remover = cutout.BiRefNet(tmp_path / "nothing.onnx")
    assert "MIT" in remover.licence and "BiRefNet" in remover.name
    with pytest.raises(cutout.CutoutModelMissing, match="get-cutout-model"):
        remover.masks([tmp_path / "a.png"])
    assert get_settings().cutouts_per_product >= 1
