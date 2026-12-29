"""What the review of protocol 2 and the flow found: each case once went wrong."""

import io
import sys
import types

import httpx
import numpy as np
import pytest
import trimesh
from PIL import Image
from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import broken_glb, claim
from naqshkaar_dashboard import birefnet, cli, flat, main, mesh, quality, webmodel
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset, GenerationJob, ProductPicture
from naqshkaar_dashboard.services import assets, flow, pictures
from naqshkaar_dashboard.storage import get_storage
from test_pictures import photo, shop  # noqa: F401 - a fixture
from test_protocol_v2 import GOOD, WORKER2, complete, finish, run, send, step
from test_publish import approved_model, supa  # noqa: F401 - a fixture
from test_publish import publish as publish_it
from test_quality import part, scene_of

WRONG = (0.5, 1.0, 0.5)


def review(client, A, asset_id, decision="approve", **body):
    front = {"front_ok": True, "notes_ok": True} if decision == "approve" else {}
    answer = client.post(f"/api/assets/{asset_id}/review", headers=A, json={"decision": decision, **front, **body})
    assert answer.status_code == 200, answer.text


def first_item(client, A):
    return client.get("/api/review", headers=A).json()["items"][0]


# ---------------------------------------------------------------- front and back


def test_nothing_is_approved_before_a_person_confirmed_its_front(client, A, W, shop, make_product):  # noqa: F811
    product = make_product(width=100, depth=60, height=60, pictures=("plain.jpg",))
    run(shop, product)
    finish(client, W, (1.0, 0.6, 0.6))
    asset_id = first_item(client, A)["candidates"][0]["id"]
    url = f"/api/assets/{asset_id}/review"
    for body in ({}, {"front_ok": False}):
        refused = client.post(url, headers=A, json={"decision": "approve", **body})
        assert refused.status_code == 409 and "front" in refused.json()["detail"]
    with Session(get_engine()) as s:
        assert s.get(Asset, asset_id).status == "in_review"
    review(client, A, asset_id, front_ok=True)
    assert client.get(f"/api/assets/{asset_id}", headers=A).json()["front_confirmed_by"] == "test admin"
    # turned: it is checked again, and the question is asked again
    client.post(f"/api/assets/{asset_id}/turn", headers=A, json={"degrees": 180})
    assets.check_pending(get_engine(), get_storage())
    after = client.get(f"/api/assets/{asset_id}", headers=A).json()
    assert after["status"] == "in_review" and after["front_confirmed_by"] is None


# ---------------------------------------------------------------- publishing again


def test_a_published_model_that_is_turned_is_published_again_under_a_new_address(client, A, W, make_product, supa):  # noqa: F811
    product = make_product()
    asset_id = approved_model(client, A, W, product)
    first = publish_it(client, A, product["id"])
    old_url = client.get(f"/api/assets/{asset_id}", headers=A).json()["web_file_url"]
    client.post(f"/api/assets/{asset_id}/turn", headers=A, json={"degrees": 180})
    assets.check_pending(get_engine(), get_storage())
    shown = client.get(f"/api/assets/{asset_id}", headers=A).json()
    assert shown["web_file_url"] != old_url and client.get(shown["web_file_url"], headers=A).status_code == 200
    review(client, A, asset_id, stretch_ok=True)
    assert step(product).action == "Publish it"
    assert [i["state"] for i in client.get("/api/publish", headers=A).json()["items"]] == ["update_ready"]
    second = publish_it(client, A, product["id"])
    assert second["message"] == "Updated." and second["model_path"] != first["model_path"]
    assert first["model_path"] not in supa.files and supa.rows[0]["model_path"] == second["model_path"]
    assert step(product).action == "Done"
    assert "nothing has changed" in publish_it(client, A, product["id"])["message"]


def test_a_new_size_of_a_published_product_has_to_be_published_again(client, A, W, db, make_product, supa):  # noqa: F811
    product = make_product()
    asset_id = approved_model(client, A, W, product)
    publish_it(client, A, product["id"])
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET width_cm = 122"))
    with Session(get_engine()) as s:
        flow.refresh_sizes(s)
        s.commit()
    assets.check_pending(get_engine(), get_storage())
    review(client, A, asset_id, stretch_ok=True)
    assert step(product).action == "Publish it"
    assert [i["state"] for i in client.get("/api/publish", headers=A).json()["items"]] == ["update_ready"]
    publish_it(client, A, product["id"])
    assert supa.rows[0]["width"] == "122.0" and len(supa.rows) == 1


def test_a_row_from_the_replace_list_is_taken_over_by_its_id(client, A, W, make_product, supa):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    supa.rows += [{"id": "hand-made", "product_url": "https://www.shop.test/products/p1/", "name": "By hand"}]
    assert publish_it(client, A, product["id"], replaces="nobody")["status"] == "skipped"
    assert publish_it(client, A, product["id"], replaces="hand-made")["status"] == "published"
    assert [r["id"] for r in supa.rows] == ["hand-made"] and supa.rows[0]["name"] == "Billy 2 Seater Sofa"


def test_the_thumbnail_is_the_picture_a_person_chose(client, A, W, db, make_product, supa):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    buffer = io.BytesIO()
    Image.new("RGB", (900, 900), (20, 40, 200)).save(buffer, "PNG")
    get_storage().write("pictures/blue", buffer.getvalue())
    with Session(get_engine()) as s:
        s.add(ProductPicture(product_id=product["id"], source_url="https://shop.test/blue.png", position=9, listed=True,
                             stored_path="pictures/blue", sha256="b1" * 32, scores={}, cutout_meta={}, chosen=True,
                             chosen_by="a person"))  # fmt: skip
        s.commit()
    result = publish_it(client, A, product["id"])
    with Image.open(io.BytesIO(supa.files[result["thumbnail_path"]][0])) as thumb:
        r, _, b = thumb.convert("RGB").getpixel((100, 100))
    assert b > 150 and r < 80


def test_a_model_approved_before_the_light_file_existed_says_what_to_do(client, A, W, db, make_product):
    product = make_product()
    approved_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.assets SET web_path = NULL"))
    now = step(product)
    assert now.who == "person" and "Make the app version again" in now.action and now.todo is None


def test_the_model_approved_last_counts_everywhere(client, A, W, db, make_product, supa):  # noqa: F811
    product = make_product()
    old, new = approved_model(client, A, W, product), approved_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.assets SET metrics = metrics || '{\"score\": 100}' WHERE id = :i"), {"i": old})
        conn.execute(text("UPDATE studio.assets SET metrics = metrics || '{\"score\": 10}' WHERE id = :i"), {"i": new})
    publish_it(client, A, product["id"])
    assert step(product).action == "Done"


# ---------------------------------------------------------------- pictures


def test_a_product_with_more_pictures_than_are_fetched_goes_on(shop, make_product):  # noqa: F811
    product = make_product(pictures=tuple(f"plain{n}.jpg" for n in range(22)))
    done = run(shop, product)
    assert (done.pictures, done.queued) == (20, 1)  # pictures_per_product


def answering(answers):
    """A shop whose servers answer by file name: a status, or 'drop' for a lost connection."""

    def reply(request):
        server.asked.append(request.url.path.rsplit("/", 1)[-1])
        answer = answers.get(server.asked[-1], 200)
        if answer == "drop":
            raise httpx.ConnectError("no network", request=request)
        buffer = io.BytesIO()
        photo().save(buffer, "PNG")
        return httpx.Response(answer, content=buffer.getvalue())

    server = pictures.PictureShop(httpx.Client(transport=httpx.MockTransport(reply)), 0.0, sleep=lambda s: None)
    server.asked = []
    return server


def error_of(name):
    with Session(get_engine()) as s:
        return s.query(ProductPicture).filter(ProductPicture.source_url.endswith(name)).one().error


def test_one_forbidden_picture_does_not_stop_the_others(env, make_product):
    one, two = make_product(pictures=("closed.jpg", "a.jpg")), make_product(pictures=("b.jpg",))
    assert run(answering({"closed.jpg": 403}), one).queued == 1
    assert "403" in error_of("closed.jpg")
    assert run(answering({}), two).queued == 1


def test_when_the_whole_server_refuses_no_picture_is_blamed(env, make_product):
    product = make_product(pictures=("a.jpg", "b.jpg"))
    shut = answering({"a.jpg": 403, "b.jpg": 403})
    done = run(shut, product)
    assert len(shut.asked) == 3 and "refused three" in done.problems[0]
    assert error_of("a.jpg") is None and error_of("b.jpg") is None
    assert run(answering({}), product).queued == 1


@pytest.mark.parametrize("trouble", ["drop", 503])
def test_a_lost_connection_is_not_the_pictures_fault(env, make_product, trouble):
    product = make_product(pictures=("a.jpg", "b.jpg"))
    done = run(answering({"a.jpg": trouble, "b.jpg": trouble}), product)
    assert len(done.problems) == 2 and error_of("a.jpg") is None
    assert run(answering({}), product).queued == 1


def test_the_remover_sees_a_turned_photo_upright(tmp_path, monkeypatch):
    class Session_:
        def __init__(self, *a, **k): ...
        def get_inputs(self):
            return [types.SimpleNamespace(name="x")]

        def run(self, _, inputs):
            return [(inputs["x"][:, :1] * 10)]  # bright stays bright

    fake = types.SimpleNamespace(InferenceSession=Session_, SessionOptions=types.SimpleNamespace)
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    img = Image.new("RGB", (400, 300), "black")
    img.paste("white", (0, 0, 200, 300))
    exif = Image.Exif()
    exif[0x0112] = 6  # to be shown turned by 90 degrees: the left half becomes the top
    img.save(tmp_path / "in.jpg", exif=exif)
    assert birefnet.main(["model", str(tmp_path / "in.jpg"), str(tmp_path / "out.png")]) == 0
    with Image.open(tmp_path / "out.png") as mask:
        assert mask.size == (300, 400)
        assert mask.getpixel((150, 50)) > 200 and mask.getpixel((150, 350)) < 50


# ---------------------------------------------------------------- what comes next


def test_a_missing_tool_makes_models_wait_and_starts_no_new_job(client, W, shop, make_product, monkeypatch):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    run(shop, product)
    monkeypatch.setattr(webmodel, "missing", lambda: "run npm ci")
    finish(client, W, GOOD, GOOD)
    assert (step(product).todo, step(product).blocker) == ("check", "run npm ci")
    monkeypatch.setattr(webmodel, "missing", lambda: None)
    assets.check_pending(get_engine(), get_storage())
    assert step(product).action == "Review it"


def test_a_check_that_crashes_asks_a_person_and_not_the_gpu(client, W, shop, make_product, monkeypatch):  # noqa: F811
    product = make_product(pictures=("plain.jpg", "plain2.jpg"))
    run(shop, product)

    def crash(data):
        raise TimeoutError("took more than 5 minutes")

    monkeypatch.setattr(webmodel, "build", crash)
    finish(client, W, GOOD, GOOD)
    now = step(product)
    assert now.who == "person" and "5 minutes" in now.blocker and "Check again" in now.action


def test_a_rug_that_fails_is_never_sent_to_the_gpu(shop, db, make_product, monkeypatch):  # noqa: F811
    product = make_product(title="Rug", width=200, depth=150, height=1.2, pictures=("plain.jpg", "plain2.jpg"))
    with db.begin() as conn:
        conn.execute(text("UPDATE public.categories SET slug = 'rug'"))
    monkeypatch.setattr(mesh, "external_resources", lambda gltf: ["image 0 points to 'elsewhere.png'"])
    assert run(shop, product).built == 1
    assert step(product).who == "person" and "corners" in step(product).action
    done = run(shop, product)
    assert (done.queued, done.built) == (0, 0)


@pytest.mark.parametrize("how", ["cancelled", "failed"])
def test_a_next_try_that_was_stopped_is_not_started_again(client, A, W, db, shop, make_product, how):  # noqa: F811
    product = make_product(pictures=("plain.jpg", "plain2.jpg"))
    run(shop, product)
    finish(client, W, broken_glb(), broken_glb())  # the one automatic try is queued now
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.generation_jobs SET status = :s WHERE status = 'queued'"), {"s": how})
    assert how in step(product).blocker
    assert run(shop, product).queued == 0 and flow.after_checks(get_engine(), get_storage()) == 0


def test_a_persons_no_outweighs_a_refused_candidate_of_the_same_try(client, A, W, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg", "plain2.jpg"))
    run(shop, product)
    finish(client, W, GOOD, broken_glb())
    review(client, A, first_item(client, A)["candidates"][0]["id"], "reject", reason="size_wrong")
    assert "size" in step(product).action and step(product).who == "person"
    assert run(shop, product).queued == 0


def test_the_picture_a_person_chose_is_not_swapped_for_another(client, A, W, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg", "plain2.jpg"))
    run(shop, product, queue=False)
    listed = client.get(f"/api/products/{product['id']}/pictures", headers=A).json()
    client.post(f"/api/pictures/{listed[1]['id']}/choose", headers=A)
    run(shop, product)
    finish(client, W, broken_glb(), broken_glb())
    finish(client, W, broken_glb(), broken_glb())  # the one automatic try, from the same picture
    assert step(product).who == "person"
    with Session(get_engine()) as s:
        assert {j.picture_id for j in s.query(GenerationJob)} == {listed[1]["id"]}


def test_a_good_model_of_an_earlier_try_can_still_be_approved(client, A, W, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    run(shop, product)
    finish(client, W, GOOD, GOOD)
    good = {c["id"] for c in first_item(client, A)["candidates"]}
    client.post(f"/api/products/{product['id']}/regenerate", headers=A, json={"engine": "mock"})
    finish(client, W, WRONG, WRONG)
    assert step(product).action == "Review it"
    assert good < {c["id"] for c in first_item(client, A)["candidates"]}


def test_a_job_completed_after_its_last_check_still_gets_its_next_try(client, W, shop, make_product):  # noqa: F811
    product = make_product(pictures=("plain.jpg",))
    run(shop, product)
    job = claim(client, W, WORKER2)
    send(client, W, job, 0, broken_glb())
    main.check_new_models()
    complete(client, W, job)
    main.sweep_stale_jobs()
    assert step(product).stage == "queued"


def test_one_product_that_cannot_be_queued_does_not_stop_the_others(client, W, shop, make_product, monkeypatch):  # noqa: F811
    one, two = make_product(pictures=("plain.jpg",)), make_product(pictures=("plain.jpg",))
    real = flow.advance_one
    for product in (one, two):
        run(shop, product)
    for _ in (one, two):
        job = claim(client, W, WORKER2)
        send(client, W, job, 0, broken_glb())
        complete(client, W, job)
    assets.check_pending(get_engine(), get_storage())

    def picky(db, storage, product_id, engine, **kw):
        if product_id == one["id"]:
            raise flow.jobs.JobError("Engine 'x' is not available")
        return real(db, storage, product_id, engine, **kw)

    monkeypatch.setattr(flow, "advance_one", picky)
    assert flow.after_checks(get_engine(), get_storage()) == 1


def test_a_calibration_product_without_a_cut_out_is_not_taken(client, A, W, db, make_product, capsys):
    make_product(title="Red Velvet Sofa")
    product = make_product(title="Grey Velvet Sofa")
    approved_model(client, A, W, product)  # approved by the earlier version: no pictures were kept
    assert cli.calibration_cmd(True, "mock") == 1
    assert "queued" not in capsys.readouterr().out


# ---------------------------------------------------------------- colours


def test_a_plain_colour_is_read_as_the_colour_it_shows():
    grey = trimesh.creation.box(extents=(1, 1, 1))
    linear = ((80 / 255 + 0.055) / 1.055) ** 2.4
    material = trimesh.visual.material.PBRMaterial(baseColorFactor=[linear, linear, linear, 1.0], metallicFactor=0.0)
    grey.visual = trimesh.visual.TextureVisuals(uv=np.zeros((len(grey.vertices), 2)), material=material)
    assert quality.sample(scene_of(grey)).colour.mean() == pytest.approx(80, abs=3)
    tinted = part((1, 1, 1), colour=(200, 200, 200))
    tinted.visual.material.baseColorFactor = [0.5, 0.5, 0.5, 1.0]
    assert quality.sample(scene_of(tinted)).colour.mean() == pytest.approx(146, abs=3)  # halved in light, not in sRGB


def test_a_dark_rug_is_not_taken_for_a_model_painted_black():
    img, mask = Image.new("RGB", (400, 300), (80, 80, 80)), Image.new("L", (400, 300), 255)
    data = flat.build("rug", img, mask, flat.find_corners(mask), width=2.0, depth=1.5, height=0.02)
    scene = trimesh.load(io.BytesIO(data), file_type="glb", force="scene")
    assert quality.blackness(quality.sample(scene)) == 0.0


