"""The pieces of a set: names, the main one, and where the app puts them."""

import json
import math
from pathlib import Path

import pytest

from naqshkaar_dashboard import parts

HERE = Path(__file__).parent
APPS = HERE.parents[3] / "Naqshkaar-FYP" / "contracts" / "fixtures" / "set-packing.json"
CASES = json.loads((HERE / "set-packing.json").read_text(encoding="utf-8"))["cases"]


def part(name, width, depth, height, category="nightstand", quantity=1, **more):
    return {"name": name, "category": category, "quantity": quantity, "width": str(width), "depth": str(depth), "height": str(height), **more}


BED = part("King bed", 193, 213.4, 121.9, "bed_king")
TABLE = part("Side table", 45, 40, 50, quantity=2)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_a_set_stands_here_as_it_will_in_the_app(case):
    pieces = [(p["category"], p.get("name", p["category"]), p["width_m"], p["depth_m"]) for p in case["parts"]]
    x, y, turn = case["at"]
    c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    got = [(x + c * a - s * b, y + s * a + c * b, (turn + t) % 360) for a, b, t in parts.spots(pieces)]
    for mine, theirs in zip(got, case["expected"], strict=True):
        assert mine == pytest.approx(tuple(theirs), abs=1e-6)


def test_our_copy_of_the_apps_cases_is_the_apps():
    if not APPS.is_file():
        pytest.skip("the app is not next to this repository")
    assert json.loads(APPS.read_text(encoding="utf-8"))["cases"] == CASES


def test_the_main_piece_is_the_largest_and_every_other_has_a_key():
    assert parts.main_place([TABLE, BED]) == 1
    assert list(parts.others([TABLE, BED])) == ["side table"]
    assert parts.how_many({"components": [TABLE, BED]}) == 3
    twice = [BED, part("Side  Table", 45, 40, 50), part("side table", 60, 40, 50)]
    assert list(parts.others(twice)) == ["side table", "side table #2"]
    assert parts.main_place([{"name": "a"}, {"name": "b"}]) == 0 and parts.main_place(None) is None


@pytest.mark.parametrize("missing", [{"width": None}, {"depth": "0"}, {"height": "NaN"}, {"height": "tall"}])
def test_a_piece_without_a_whole_size_has_none(missing):
    assert parts.size_cm({**TABLE, **missing}) is None
    assert parts.one_by_one([BED, {**TABLE, **missing}]) is None


def test_a_piece_seen_as_a_product_has_its_own_name_and_size_and_no_pieces():
    product = {"title": "Harold", "components": [BED, TABLE], "width_cm": 1, "depth_cm": 1, "height_cm": 1, "category_id": 7}
    seen = parts.as_product(product, "side table", 3)
    assert (seen["title"], str(seen["width_cm"]), seen["category_id"], seen["components"]) == ("Harold: Side table", "45", 3, None)
    assert parts.as_product(product, "king bed", 3) is None  # the main piece is the product itself
    assert parts.as_product(product, "stool", 3) is None
