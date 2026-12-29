"""Sets: every way to a piece's model, each piece checked at its own size, and what the app gets."""

import io
import json

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import WORKER, claim, do_task
from naqshkaar_dashboard import mesh
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Asset, ProductPicture
from naqshkaar_dashboard.services import pieces, publish
from naqshkaar_dashboard.storage import get_storage
from test_live import do, one, state  # noqa: F401 - `one` is a fixture
from test_publish import supa  # noqa: F401 - a fixture
from test_split import glb

SOFA = {"name": "Three seater", "category": "sofa", "quantity": 1, "width": "200", "depth": "90", "height": "80"}
SEAT = {"name": "One seater", "category": "sofa", "quantity": 2, "width": "90", "depth": "85", "height": "80"}


def ours(supa) -> set[str]:  # noqa: F811
    return publish.files_in(supa.rows[1])


def write_pieces(client, A, product, *components, version=None):
    answer = client.patch(f"/api/products/{product}", headers=A, json={"version": version, "changes": {"components": list(components)}})
    assert answer.status_code == 200, answer.text
    return answer.json()


def the_set(client, A, product):
    answer = client.get(f"/api/products/{product}/set", headers=A)
    assert answer.status_code == 200, answer.text
    return answer.json()


def piece(client, A, product, key="one seater"):
    return next(p for p in the_set(client, A, product)["pieces"] if p["key"] == key)


def upload(client, A, product, data, key=None):
    answer = client.post(f"/api/products/{product}/model" + (f"?piece={key}" if key else ""), headers=A,
                         files={"file": ("m.glb", data, "model/gltf-binary")})  # fmt: skip
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


def check(client, A, asset_id):
    from naqshkaar_dashboard.services import assets

    assets.check_pending(get_engine(), get_storage())
    return client.get(f"/api/assets/{asset_id}", headers=A).json()


def approve(client, A, asset_id):
    answer = client.post(f"/api/assets/{asset_id}/review", headers=A,
                         json={"decision": "approve", "front_ok": True, "notes_ok": True, "stretch_ok": True})  # fmt: skip
    assert answer.status_code == 200, answer.text
    return answer.json()


def photo(boxes, mode="RGB") -> bytes:
    img = Image.new(mode, (1200, 900), "white" if mode == "RGB" else (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for box in boxes:
        draw.rectangle(box, fill=(120, 80, 60, 255) if mode == "RGBA" else (120, 80, 60))
    buffer = io.BytesIO()
    img.save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def sofas(client, A, make_product):
    """A sofa set written down by a person: a three seater and two one seaters."""
    product = make_product(title="Harold Sofa Set", width=300, depth=90, height=80)["id"]
    write_pieces(client, A, product, SOFA, SEAT)
    return product


# ------------------------------------------------------------------------------ the list


def test_a_product_that_is_a_set_by_name_only_gets_its_pieces_and_the_size_of_the_largest(client, A, sofas, db):
    shown = client.get(f"/api/products/{sofas}", headers=A).json()
    assert (shown["dimensions"]["width_cm"], shown["pieces"]) == (200, 3)
    found = the_set(client, A, sofas)
    assert [(p["key"], p["main"], p["quantity"], p["state"]) for p in found["pieces"]] == [
        ("three seater", True, 1, "none"), ("one seater", False, 2, "none")]  # fmt: skip
    assert [(p["key"], p["turn"]) for p in found["placed"]] == [("three seater", 0), ("one seater", 90), ("one seater", 270)]
    assert found["count"] == 3
    with db.connect() as conn:  # the store's own row is as it was
        assert conn.execute(text("SELECT width_cm, components FROM public.products WHERE id = :i"), {"i": sofas}).one() == (300, None)
    lists = client.get("/api/products?search=Harold", headers=A).json()["items"]
    assert lists[0]["pieces"] == 3


def test_a_piece_without_a_size_is_said_and_holds_the_set_back(client, A, sofas):
    write_pieces(client, A, sofas, SOFA, {k: v for k, v in SEAT.items() if k not in ("width", "depth", "height")})
    assert piece(client, A, sofas)["state"] == "no_size" and the_set(client, A, sofas)["placed"] is None
    with Session(get_engine()) as s:
        reasons = publish.blockers(s, get_storage(), sofas)[0]
    assert any("“One seater” has no size" in r for r in reasons)


def test_a_new_name_takes_its_models_along_and_pieces_can_change_places(client, A, sofas):
    seat = upload(client, A, sofas, glb((0.9, 0.8, 0.85, 0, 0)), "one seater")
    main = upload(client, A, sofas, glb((2.0, 0.8, 0.9, 0, 0)))
    write_pieces(client, A, sofas, SOFA, {**SEAT, "name": "Armchair", "was": "one seater"})
    assert [m["id"] for m in piece(client, A, sofas, "armchair")["models"]] == [seat]
    # now the armchair is the largest: it becomes the product itself, and the sofa a piece
    write_pieces(client, A, sofas, SOFA, {**SEAT, "name": "Armchair", "width": "300", "was": "armchair"})
    found = {p["key"]: p for p in the_set(client, A, sofas)["pieces"]}
    assert found["armchair"]["main"] and [m["id"] for m in found["armchair"]["models"]] == [seat]
    assert [m["id"] for m in found["three seater"]["models"]] == [main]
    # a piece that is gone does not leave its models to another one that gets its name
    big = {**SEAT, "name": "Armchair", "width": "300"}
    write_pieces(client, A, sofas, big, SOFA, {**SEAT, "name": "Stool"})
    stool = upload(client, A, sofas, glb((0.9, 0.8, 0.85, 0, 0)), "stool")
    write_pieces(client, A, sofas, big, {**SEAT, "name": "Three seater", "was": "stool"})
    assert [m["id"] for m in piece(client, A, sofas, "three seater")["models"]] == [stool]


# ------------------------------------------------------------------------------ ways to a model


def test_a_piece_is_checked_and_reviewed_at_its_own_size_and_the_product_stays_without(client, A, sofas):
    asset_id = upload(client, A, sofas, glb((0.9, 0.8, 0.85, 0, 0)), "one seater")
    seen = check(client, A, asset_id)
    assert seen["status"] == "in_review" and seen["piece"] == "one seater"
    assert seen["fitted_extents_m"]["width"] == pytest.approx(0.9, abs=0.005)
    review = client.get("/api/review?all=true", headers=A).json()["items"]
    [mine] = [i for i in review if i["piece"]]
    assert mine["product"]["title"] == "Harold Sofa Set: One seater" and mine["product"]["dimensions"]["width_cm"] == 90
    assert client.get(f"/api/review/{sofas}?piece=one seater", headers=A).json()["items"][0]["candidates"][0]["id"] == asset_id
    approve(client, A, asset_id)
    found = the_set(client, A, sofas)
    assert [p["state"] for p in found["pieces"]] == ["none", "approved"]
    assert [bool(p["file_url"]) for p in found["placed"]] == [False, True, True]  # two equal pieces, one model
    shown = client.get(f"/api/products/{sofas}", headers=A).json()
    assert shown["status_3d"] == "none"  # a chair's model is not the sofa's


def test_a_changed_size_of_one_piece_makes_only_its_own_model_old(client, A, sofas):
    seat = approve(client, A, check(client, A, upload(client, A, sofas, glb((0.9, 0.8, 0.85, 0, 0)), "one seater"))["id"])["id"]
    main = approve(client, A, check(client, A, upload(client, A, sofas, glb((2.0, 0.8, 0.9, 0, 0))))["id"])["id"]
    write_pieces(client, A, sofas, SOFA, {**SEAT, "width": "95"})
    from naqshkaar_dashboard.services import flow

    with Session(get_engine()) as s:
        flow.refresh_sizes(s)
        s.commit()
        assert s.get(Asset, seat).status == "received" and s.get(Asset, main).status == "approved"
    assert check(client, A, seat)["target_dimensions_cm"]["width"] == 95


def test_a_piece_is_made_from_its_own_photo(client, A, W, sofas):
    taken = client.post(f"/api/products/{sofas}/pictures", headers=A, files={"file": ("seat.png", photo([(300, 200, 900, 800)], "RGBA"))}).json()
    given = client.post(f"/api/pictures/{taken['id']}/piece", headers=A, json={"piece": "one seater"}).json()
    assert given["piece"] == "one seater" and given["chosen"]
    made = client.post("/api/jobs", headers=A, json={"product_id": sofas, "engine": "mock", "picture_ids": [taken["id"]]}).json()
    job = client.get(f"/api/jobs/{made['job_id']}", headers=A).json()
    assert job["piece"] == "one seater" and job["target_dimensions_cm"]["width"] == 90
    sent = claim(client, W, WORKER)
    assert sent["product"]["name"] == "Harold Sofa Set: One seater" and sent["target_dimensions_m"]["width"] == 0.9
    assert client.get("/api/jobs", headers=A).json()["items"][0]["product_title"] == "Harold Sofa Set: one seater"
    assert piece(client, A, sofas)["state"] == "making"
    # the product's own way is not touched by it
    listed = client.get(f"/api/products/{sofas}", headers=A).json()
    assert listed["status_3d"] == "none"
    back = client.post(f"/api/pictures/{taken['id']}/piece", headers=A, json={"piece": None}).json()
    assert back["piece"] is None


def test_pictures_of_two_pieces_do_not_make_one_model(client, A, sofas):
    ids = [client.post(f"/api/products/{sofas}/pictures", headers=A, files={"file": (f"{n}.png", photo([(300, 200, 900, 700 + n)], "RGBA"))})
           .json()["id"] for n in range(2)]  # fmt: skip
    client.post(f"/api/pictures/{ids[0]}/piece", headers=A, json={"piece": "one seater"})
    answer = client.post("/api/jobs", headers=A, json={"product_id": sofas, "engine": "mock", "picture_ids": ids, "params": {"several_pictures": "cycle"}})
    assert answer.status_code == 422 and "different pieces" in answer.json()["detail"]


def test_a_piece_is_cut_out_of_the_sets_photo_and_a_hidden_side_is_said(client, A, W, sofas):
    # the whole set: a wide sofa, and a seat that touches it at its right side
    whole = client.post(f"/api/products/{sofas}/pictures", headers=A, files={"file": ("set.png", photo([(50, 300, 700, 800), (704, 350, 1100, 800)]))}).json()
    client.put(f"/api/pictures/{whole['id']}/mask", headers=A,
               files={"file": ("m.png", photo([(50, 300, 700, 800), (704, 350, 1100, 800)], "RGBA"))})  # fmt: skip
    copy = client.post(f"/api/pictures/{whole['id']}/piece", headers=A, json={"piece": "one seater", "cut_out": True}).json()
    assert copy["id"] != whole["id"] and copy["piece"] == "one seater" and copy["cutout_url"] is None and copy["original_url"]
    too_soon = client.post("/api/jobs", headers=A, json={"product_id": sofas, "engine": "mock", "picture_ids": [copy["id"]]})
    assert too_soon.status_code == 409 and "Click the object" in too_soon.json()["detail"]
    saved = client.put(f"/api/pictures/{copy['id']}/mask", headers=A, files={"file": ("m.png", photo([(704, 350, 1100, 800)], "RGBA"))})
    assert saved.status_code == 200 and saved.json()["cutout_url"] != whole["cutout_url"]
    again = client.post(f"/api/pictures/{whole['id']}/piece", headers=A, json={"piece": "one seater", "cut_out": True}).json()
    assert again["id"] == copy["id"]  # asked twice: the same one
    made = client.post("/api/jobs", headers=A, json={"product_id": sofas, "engine": "mock", "picture_ids": [copy["id"]]})
    assert made.status_code == 201, made.text
    job = claim(client, W, WORKER)
    sent = client.post(f"/api/worker/jobs/{job['job_id']}/result", headers=W, data={"worker_id": "gpu-1", "meta": "{}"},
                       files={"file": ("m.glb", glb((0.9, 0.8, 0.85, 0, 0)), "model/gltf-binary")})  # fmt: skip
    assert sent.status_code == 200, sent.text
    notes = check(client, A, piece(client, A, sofas)["models"][0]["id"])["notes"]
    assert any(n["message"].startswith("Part of it is hidden in the photo") for n in notes)


def test_a_piece_that_stands_free_in_the_photo_has_no_such_note(client, A, sofas):
    boxes = [(50, 300, 600, 800), (800, 350, 1150, 800)]
    whole = client.post(f"/api/products/{sofas}/pictures", headers=A, files={"file": ("set.png", photo(boxes))}).json()
    client.put(f"/api/pictures/{whole['id']}/mask", headers=A, files={"file": ("m.png", photo(boxes, "RGBA"))})
    copy = client.post(f"/api/pictures/{whole['id']}/piece", headers=A, json={"piece": "one seater", "cut_out": True}).json()
    client.put(f"/api/pictures/{copy['id']}/mask", headers=A, files={"file": ("m.png", photo(boxes[1:], "RGBA"))})
    with Session(get_engine()) as s:
        assert s.get(ProductPicture, copy["id"]).cutout_meta["notes"] == []


def test_the_same_piece_sold_alone_lends_its_model(client, A, sofas, make_product):
    alone = make_product(title="Harold One Seater", width=92, depth=85, height=80)["id"]
    other_line = make_product(title="Billy One Seater", width=90, depth=85, height=80)["id"]
    [offer] = piece(client, A, sofas)["sold_alone"]
    assert offer["product_id"] == alone and offer["asset_id"] is None and other_line != alone  # it has no model yet
    asset_id = upload(client, A, alone, glb((0.92, 0.8, 0.85, 0, 0)))
    refused = client.post(f"/api/products/{sofas}/set/model", headers=A, json={"piece": "one seater", "asset_id": asset_id})
    assert refused.status_code == 409
    approve(client, A, check(client, A, asset_id)["id"])
    [offer] = piece(client, A, sofas)["sold_alone"]
    assert offer["asset_id"] == asset_id and offer["difference"] == pytest.approx(2 / 90, abs=1e-3)
    mine = client.post(f"/api/products/{sofas}/set/model", headers=A, json={"piece": "one seater", "asset_id": asset_id}).json()
    seen = check(client, A, mine["id"])
    assert seen["status"] == "in_review" and seen["fitted_extents_m"]["width"] == pytest.approx(0.9, abs=0.005)
    # deleting the other product's model does not take ours away
    with Session(get_engine()) as s:
        assert s.get(Asset, mine["id"]).glb_path != s.get(Asset, asset_id).glb_path


def test_the_model_of_the_whole_set_is_split(client, A, sofas):
    whole = upload(client, A, sofas, glb((2.0, 0.8, 0.9, 0, 0), (0.9, 0.8, 0.85, -1.6, 0), (0.9, 0.8, 0.85, 1.6, 0)))
    assert client.get(f"/api/assets/{whole}/split", headers=A).status_code == 409  # not checked yet
    assert check(client, A, whole)["shown_as_a_box"]  # three pieces pressed into the size of one
    view = client.get(f"/api/assets/{whole}/split", headers=A).json()
    assert view["front"].startswith("data:image/webp;base64,") and len(view["pieces"]) == 2
    assert view["size_m"][0] / view["size_m"][2] == pytest.approx(4.1 / 0.9, rel=0.01)  # its own proportions
    made = client.post(f"/api/assets/{whole}/split", headers=A,
                       json={"x": [0.24, 0.76], "z": [], "names": [["one seater", "three seater", "one seater"]]})  # fmt: skip
    assert made.status_code == 201, made.text
    found = {a["piece"]: check(client, A, a["id"]) for a in made.json()["items"]}
    assert set(found) == {None, "one seater"} and all(a["status"] == "in_review" and not a["shown_as_a_box"] for a in found.values())
    old = client.get(f"/api/assets/{whole}", headers=A).json()
    assert old["status"] == "rejected" and old["review_note"] == "It was split into its pieces."
    assert client.get(f"/api/assets/{found['one seater']['id']}/split", headers=A).status_code == 409


def test_a_wide_set_that_was_turned_to_fit_its_bed_is_shown_the_right_way(client, A, make_product, db):
    """A bed is deeper than wide, the bed with its tables is wider than deep: the check of the whole model turned it."""
    with db.begin() as conn:
        conn.execute(text("INSERT INTO public.categories (name, slug, placement_type) VALUES ('King beds', 'bed_king', 'floor'), "
                          "('Side tables', 'nightstand', 'floor')"))  # fmt: skip
    product = make_product(title="Blair Bed Set", width=187, depth=201, height=119)["id"]
    write_pieces(client, A, product, {"name": "Bed", "category": "bed_king", "quantity": 1, "width": "187", "depth": "201", "height": "119"},
                 {"name": "Side table", "category": "nightstand", "quantity": 2, "width": "48", "depth": "39", "height": "46"})  # fmt: skip
    whole = upload(client, A, product, glb((1.87, 1.19, 2.01, 0, 0), (0.48, 0.46, 0.39, -1.25, -0.8), (0.48, 0.46, 0.39, 1.25, -0.8)))
    assert check(client, A, whole)["auto_yaw_deg"] == 90
    view = client.get(f"/api/assets/{whole}/split", headers=A).json()
    assert view["turn"] == 270 and view["size_m"][0] / view["size_m"][2] == pytest.approx(2.98 / 2.01, rel=0.01)
    assert view["how"] == "gaps" and view["names"] == [["side table", "bed", "side table"]]
    other = client.get(f"/api/assets/{whole}/split?turn=0", headers=A).json()  # a person turned it
    assert other["turn"] == 0 and other["size_m"][0] < other["size_m"][2]
    made = client.post(f"/api/assets/{whole}/split", headers=A, json={k: view[k] for k in ("x", "z", "names", "turn")}).json()["items"]
    for a in made:
        assert not check(client, A, a["id"])["shown_as_a_box"]


def test_only_real_pieces_can_be_named(client, A, sofas, make_product):
    whole = check(client, A, upload(client, A, sofas, glb((2.0, 0.8, 0.9, 0, 0), (0.9, 0.8, 0.85, 1.6, 0))))["id"]
    wrong = client.post(f"/api/assets/{whole}/split", headers=A, json={"x": [0.7], "z": [], "names": [["three seater", "stool"]]})
    assert wrong.status_code == 404 and client.get(f"/api/assets/{whole}", headers=A).json()["status"] == "in_review"
    single = make_product()["id"]
    alone = check(client, A, upload(client, A, single, glb((1.2, 0.7, 0.7, 0, 0))))["id"]
    assert "one piece" in client.get(f"/api/assets/{alone}/split", headers=A).json()["detail"]


# ------------------------------------------------------------------------------ the app


def test_a_set_is_published_with_a_model_per_piece_and_a_box_where_there_is_none(client, A, one, supa):  # noqa: F811
    write_pieces(client, A, one, {**SOFA, "width": "119.4", "depth": "71.1", "height": "71.1"}, {**SEAT, "width": "60", "depth": "60", "height": "70"})
    from naqshkaar_dashboard.services import assets, flow

    with Session(get_engine()) as s:  # it is fitted to the size of the largest piece now
        flow.refresh_sizes(s)
        s.commit()
    assets.check_pending(get_engine(), get_storage())
    contract = json.loads((get_settings().contract_dir / "examples.json").read_text(encoding="utf-8"))["valid"][0]
    supa.rows.append({"id": "theirs", **contract, "product_url": "https://other.test/x"})  # the table has every column
    first = do(client, A, one, "publish")
    assert "One of its pieces will be a labelled box" in first["message"]
    row = supa.rows[1]
    assert [("model_path" in p, p["quantity"]) for p in row["components"]] == [(False, 1), (False, 2)]
    assert all("size_source" not in p for p in row["components"])
    seat = approve(client, A, check(client, A, upload(client, A, one, glb((0.6, 0.7, 0.6, 0, 0)), "one seater"))["id"])["id"]
    now = state(client, A, one)
    assert now["state"] == "update_ready" and "components" in now["changed"] and "(model" in now["changed"]["components"]["here"]
    do(client, A, one, "publish")
    row = supa.rows[1]
    path = row["components"][1]["model_path"]
    assert path.startswith("models/sofa/") and "one-seater" in path and set(supa.files) == ours(supa) and len(supa.files) == 3
    assert state(client, A, one)["state"] == "published" and state(client, A, one)["boxes"] == []
    again = do(client, A, one, "again")
    assert again["status"] == "published" and supa.rows[1]["components"][1]["model_path"] != path
    assert set(supa.files) == ours(supa) and state(client, A, one)["state"] == "published"
    # the piece's model goes to the bin: the set stays, that piece is a box again
    gone = client.post("/api/bin", headers=A, json={"kind": "model", "ref": seat})
    assert gone.status_code == 200, gone.text
    assert state(client, A, one)["state"] == "update_ready" and len(state(client, A, one)["boxes"]) == 1
    do(client, A, one, "publish")
    assert "model_path" not in supa.rows[1]["components"][1] and set(supa.files) == ours(supa)


def test_the_app_file_of_a_piece_has_its_size(client, A, sofas):
    asset_id = check(client, A, upload(client, A, sofas, glb((0.9, 0.8, 0.85, 0, 0)), "one seater"))["id"]
    data = client.get(f"/api/assets/{asset_id}/web-file", headers=A).content
    assert mesh.read_glb(data)[0]["asset"]["version"] == "2.0"


def test_keys_of_pieces_are_plain_names():
    assert pieces._line_word("Harold King Bed With 2 Side Tables") == "harold" and pieces._line_word("King Bed") is None
    assert pieces._same_kind("side_table", "nightstand") and pieces._same_kind("bed_king", "bed_double") and not pieces._same_kind("sofa", "bed_king")


def test_the_task_that_cuts_out_takes_a_piece_too(client, A, sofas):
    taken = client.post(f"/api/products/{sofas}/pictures", headers=A, files={"file": ("seat.png", photo([(300, 200, 900, 800)]))}).json()
    client.post(f"/api/pictures/{taken['id']}/piece", headers=A, json={"piece": "one seater"})
    made = client.post("/api/jobs", headers=A, json={"product_id": sofas, "engine": "mock", "picture_ids": [taken["id"]]}).json()
    done = do_task(client, A, made["task_id"])["result"]
    assert client.get(f"/api/jobs/{done['job_id']}", headers=A).json()["piece"] == "one seater"
