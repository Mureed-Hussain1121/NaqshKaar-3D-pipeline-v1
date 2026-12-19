"""Contract v1 (contract/catalogue-product/v1), the app's own check of a file, and the list of rows to replace."""

import hashlib
import io
import json

import httpx
import pytest
import trimesh
from sqlalchemy import text
from sqlalchemy.orm import Session

from fake_supabase import KEY
from naqshkaar_dashboard import webmodel
from naqshkaar_dashboard.config import BACKEND_ROOT, get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.services import app_check, publish, replace
from naqshkaar_dashboard.storage import get_storage
from naqshkaar_dashboard.supabase import Supabase
from test_publish import approved_model, supa  # noqa: F401 - a fixture
from test_publish import publish as send
from test_quality import needs_node, part

FOLDER = BACKEND_ROOT.parent / "contract" / "catalogue-product" / "v1"
NEW_COLUMNS = {"source_product_id", "line_id", "variant_label", "in_stock", "dimension_source", "dimension_confidence", "components"}

# The same two files live in the scraper's and the app's repository. A change is a new version, in all three.
PINNED = {
    "schema.json": "3a4971a69cbf1422c80e48272548c8c67282602b59a584caf777aa31023b56ad",
    "examples.json": "97038c99af1faa52da7ec94bdf8b08a143b31a153543ed95aabf231164b34611",
}


def test_this_copy_of_the_contract_is_the_shared_one():
    sums = dict(reversed(line.split()) for line in (FOLDER / "SHA256SUMS").read_text().splitlines() if line.strip())
    for name, expected in PINNED.items():
        assert hashlib.sha256((FOLDER / name).read_bytes()).hexdigest() == expected == sums[name]


def test_the_shared_examples_are_judged_the_same_way_here():
    examples = json.loads((FOLDER / "examples.json").read_text(encoding="utf-8"))
    valid, invalid = examples["valid"], examples["invalid"]
    assert valid and invalid
    for example in valid:
        assert publish.contract_problems(example) == []
    for example in invalid:
        row = {**valid[0], **example["change"]}
        assert publish.contract_problems(row), example["why"]


# ---------------------------------------------------------------- the row


def test_the_row_follows_the_contract_exactly(client, A, W, make_product, db, supa):  # noqa: F811
    product = make_product()
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET price = 1234.1, in_stock = true, line_id = 'habitt:77', "
                          "variant_label = 'Red', brand = 'Furniture'"))  # fmt: skip
    approved_model(client, A, W, product)
    supa.rows.append({"id": "other", "product_url": "https://shop.test/x", **dict.fromkeys(NEW_COLUMNS)})
    result = send(client, A, product["id"])
    assert result["status"] == "published", result
    row = supa.rows[1]
    stored = {k: v for k, v in row.items() if k not in ("id", "created_at", "updated_at")}
    assert publish.contract_problems(stored) == []
    assert (row["price"], row["width"], row["depth"]) == ("1234.10", "119.4", "71.1")  # text: no float anywhere
    assert (row["line_id"], row["variant_label"], row["in_stock"], row["category"]) == ("habitt:77", "Red", True, "sofa")
    assert not [k for k, v in row.items() if isinstance(v, float)]


def test_columns_the_table_does_not_have_are_not_sent_and_a_sold_out_product_is_switched_off(client, A, W, make_product, db, supa):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET in_stock = false"))
    supa.rows.append({"id": "old", "product_url": "https://shop.test/x", "in_stock_text": ""})
    assert send(client, A, product["id"])["status"] == "published"
    assert NEW_COLUMNS.isdisjoint(supa.rows[1]) and supa.rows[1]["is_active"] is False
    # once the owner has added the column, stock is said as it is and the row stays active
    for row in supa.rows:
        row["in_stock"] = None
    client.post("/api/publish/refresh", headers=A)
    assert (supa.rows[1]["in_stock"], supa.rows[1]["is_active"]) == (False, True)


@pytest.mark.parametrize(("change", "words"), [
    ("public.categories SET slug = 'ceiling_light'", "no category"),
    ("public.products SET review_reasons = '{dimension_name_mismatch}'", "does not match the product's name"),
    ("public.products SET dimension_confidence = 'low'", "not certain"),
    ("public.products SET currency = 'USD'", "PKR"),
    ("public.products SET price = 0", "No price"),
])  # fmt: skip
def test_a_product_with_an_open_question_is_never_published(client, A, W, make_product, db, supa, change, words):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text(f"UPDATE {change}"))
    result = send(client, A, product["id"])
    assert result["status"] == "skipped" and words in result["message"] and supa.files == {}


def test_a_row_that_breaks_the_contract_is_not_sent(client, A, W, make_product, db, supa):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET product_url = 'http://shop.test/p1'"))
    result = send(client, A, product["id"])
    assert result["status"] == "skipped" and "product_url" in result["message"] and supa.files == {}


def test_a_mock_model_may_only_be_rehearsed(client, A, W, make_product, db, supa):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.assets SET engine_code = 'mock'"))
    shown = send(client, A, product["id"], dry_run=True)
    assert shown["status"] == "dry_run" and shown["message"].startswith("Rehearsal only") and shown["row"]
    assert supa.files == {} and supa.rows == []


@pytest.mark.parametrize(("url", "here"), [
    ("http://127.0.0.1:9999", True), ("http://localhost:1", True), ("https://abc.supabase.co", False), ("", False),
    ("https://localhost.evil.test", False),
])  # fmt: skip
def test_only_an_address_on_this_computer_is_a_stand_in(url, here):
    assert publish._is_this_computer(url) is here


def test_publishing_again_does_nothing_until_something_changes(client, A, W, make_product, db, supa):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    send(client, A, product["id"])
    writes = len([c for c in supa.calls if not c.startswith("GET")])
    again = send(client, A, product["id"])
    assert again["status"] == "skipped" and "nothing has changed" in again["message"]
    assert len([c for c in supa.calls if not c.startswith("GET")]) == writes
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET price = 999"))
    assert send(client, A, product["id"])["message"] == "Updated." and supa.rows[0]["price"] == "999.00"
    assert len(supa.rows) == 1


# ---------------------------------------------------------------- the app's own check


@pytest.fixture
def real_app(env, monkeypatch):
    monkeypatch.setenv("APP_CHECK", "required")
    get_settings.cache_clear()
    if app_check._python(get_settings().app_repo.resolve()) is None:
        pytest.skip("Naqshkaar's repository is not next to this one")


@pytest.mark.node
@needs_node[1]
def test_naqshkaars_own_code_accepts_what_we_would_publish_and_refuses_a_wrong_size(real_app, tmp_path):
    light, _ = webmodel.build(trimesh.Scene(part((1.194, 0.711, 0.71), at=(0, 0.3555, 0))).export(file_type="glb"))
    (tmp_path / "m.glb").write_bytes(light)
    assert app_check.check(tmp_path / "m.glb", "119.4", "71.0", "71.1").ok
    wrong = app_check.check(tmp_path / "m.glb", "200.0", "71.0", "71.1")
    assert not wrong.ok and "would refuse" in wrong.message and "width" in wrong.message
    (tmp_path / "x.glb").write_bytes(b"not a model at all, but long enough")
    assert "not_glb" in app_check.check(tmp_path / "x.glb", "1", "1", "1").message


def test_without_the_app_nothing_is_published(client, A, W, make_product, supa, monkeypatch, tmp_path):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    monkeypatch.setenv("APP_CHECK", "required")
    monkeypatch.setenv("APP_REPO", str(tmp_path / "nowhere"))
    get_settings.cache_clear()
    result = send(client, A, product["id"])
    assert result["status"] == "skipped" and "APP_REPO" in result["message"] and supa.files == {}


# ---------------------------------------------------------------- the rows entered by hand


def test_the_list_of_old_against_new_reads_only_and_finds_the_right_variant(client, A, W, make_product, db, supa):  # noqa: F811
    red, grey = make_product(title="Billy 2 Seater Sofa (Red)"), make_product(title="Billy 2 Seater Sofa (Grey)")
    with db.begin() as conn:
        for product, variant, colour in ((red, 1, "Red"), (grey, 2, "Grey")):
            conn.execute(text("UPDATE public.products SET product_url = :u, variant_label = :c, color = :c WHERE id = :i"),
                         {"u": f"https://shop.test/products/billy?variant={variant}", "c": colour, "i": product["id"]})  # fmt: skip
    approved_model(client, A, W, grey)
    supa.rows += [
        {"id": "a", "name": "Billy 2 Seater Sofa", "product_url": "https://shop.test/products/billy/", "color": "Grey", "price": 1, "width": 100},
        {"id": "b", "name": "Billy 2 Seater Sofa Red", "product_url": "https://www.shop.test/products/billy?variant=1"},
        {"id": "c", "name": "A lamp nobody sells", "product_url": "https://shop.test/products/lamp"},
    ]  # fmt: skip
    before = json.dumps(supa.rows)
    supabase = Supabase("https://sb.test", KEY, "naqshkaar-products", "products", transport=httpx.MockTransport(supa))
    with Session(get_engine()) as s:
        changes = {c.supabase_id: c for c in replace.plan(s, get_storage(), supabase)}
    assert (changes["a"].product_id, changes["a"].matched_by, changes["a"].ready) == (grey["id"], "page", True)
    assert (changes["b"].product_id, changes["b"].matched_by, changes["b"].ready) == (red["id"], "link", False)
    assert "No approved model yet." in changes["b"].why_not and changes["a"].others == [red["id"]]
    assert changes["c"].product_id is None
    assert json.dumps(supa.rows) == before and not [c for c in supa.calls if not c.startswith("GET")]
    listing = replace.render(list(changes.values()))
    assert "| price * | 1 | 1000.00 |" in listing and "3 rows; 1 can be replaced now" in listing


def test_a_row_this_dashboard_published_is_not_on_the_list(client, A, W, make_product, supa):  # noqa: F811
    product = make_product()
    approved_model(client, A, W, product)
    send(client, A, product["id"])
    supabase = Supabase("https://sb.test", KEY, "naqshkaar-products", "products", transport=httpx.MockTransport(supa))
    with Session(get_engine()) as s:
        assert replace.plan(s, get_storage(), supabase) == []
    assert io.BytesIO(supa.files[next(iter(supa.files))][0]).read(4) in (b"glTF", b"RIFF")
