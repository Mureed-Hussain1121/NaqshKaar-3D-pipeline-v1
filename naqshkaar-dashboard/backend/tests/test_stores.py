"""The Stores page: the scraper's own program is started, followed, stopped, and asked; held products are settled."""

import json
import sys
import textwrap
from datetime import datetime

import pytest
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import text
from sqlalchemy.orm import Session

from helpers import do_task
from naqshkaar_dashboard import read_sizes
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import Task
from naqshkaar_dashboard.services import options, stores, tasks
from naqshkaar_dashboard.storage import get_storage

FAKE = '''
import json, os, sys, time
from pathlib import Path
here = Path(__file__).parents[2]
args = sys.argv[1:]
with (here / "asked.jsonl").open("a") as f:
    f.write(json.dumps({"args": args, "env": sorted(os.environ), "cwd": os.getcwd()}) + "\\n")
say = lambda **e: print(json.dumps(e), flush=True)
mode = (here / "mode").read_text() if (here / "mode").exists() else "good"
if args[0] == "doctor":
    say(ready=True, findings=[{"code": "database", "state": "ok", "text": "fine", "store": None, "todo": ""}])
elif args[0] == "stop":
    (here / "stop").write_text("x")
elif args[0] in ("accept-change", "refuse-change"):
    if args[1] == "404": sys.stderr.write("no held change"); sys.exit(2)
    print("Taken over: price")
elif args[0] == "scrape":
    say(event="start", store=args[1], scope="x", pause_seconds=1)
    if mode == "error": say(event="error", message="Database error: it is off"); sys.exit(1)
    if mode == "silent": sys.exit(1)
    for n in range(1, 4):
        say(event="request", number=n)
        say(event="product", kind="updated", title=f"Sofa {n}", url="u", detail="price",
            counts={"products": n, "new": 0, "updated": n, "unchanged": 0, "rejected": 0, "errors": 0, "flagged": 0, "held": 1})
        if mode == "slow":
            for _ in range(200):
                if (here / "stop").exists():
                    say(event="end", status="stopped", run_id=1, counts={"products": n}, notes=["stopped by a person"], requests=n, gone=0); sys.exit(4)
                time.sleep(0.05)
    status = {"failed": "failed"}.get(mode, "success")
    say(event="end", status=status, run_id=1, counts={"products": 3, "new": 0, "updated": 3, "held": 1},
        notes=["1 product(s) have a change that waits for a person"] if status == "success" else ["discovery stopped: habitt.com refused"], requests=3, gone=0)
'''


@pytest.fixture
def folder(tmp_path, monkeypatch, db):
    """A scraper that says what the real one says, and writes down what it was asked."""
    place = tmp_path / "scraper"
    (place / "src" / "catalogue").mkdir(parents=True)
    (place / "src" / "catalogue" / "__init__.py").write_text("")
    (place / "src" / "catalogue" / "cli.py").write_text(textwrap.dedent(FAKE), encoding="utf-8")
    monkeypatch.setattr(stores, "python_of", lambda folder: sys.executable)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "never-hand-this-over")
    with Session(get_engine()) as s:
        options.put(s, "scraper_folder", str(place), "test")
        s.commit()
    return place


def asked(folder):
    return [json.loads(line) for line in (folder / "asked.jsonl").read_text().splitlines()]


def start(client, A, way="known", store="habitt"):
    answer = client.post(f"/api/stores/{store}/run", headers=A, json={"way": way})
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


# ------------------------------------------------------------------------------ runs


def test_a_run_is_the_scrapers_own_program_in_its_own_folder_without_our_keys(client, A, folder):
    first = start(client, A)
    assert start(client, A, "all") == first  # one run of a store at a time
    done = do_task(client, A, first)
    assert done["message"] == "3 request(s) to the store; 3 products: 0 new, 3 changed, 0 not read; 1 with a strange change"
    assert done["problems"] == ["1 product(s) have a change that waits for a person"]
    [run] = asked(folder)
    assert run["args"] == ["scrape", "habitt", "--known", "--events"] and run["cwd"] == str(folder)
    assert not [name for name in run["env"] if "SUPABASE" in name or "DATABASE" in name or "KEY" in name]
    lines = client.get(f"/api/stores/runs/{first}/log", headers=A).json()["lines"]
    assert lines[0]["event"] == "start" and lines[-1]["event"] == "end"
    [note] = [h for h in client.get("/api/history", headers=A).json()["items"] if h["what"] == "scraper"]
    assert note["ref"] == "habitt" and note["after"]["status"] == "success"


@pytest.mark.parametrize(("mode", "words"), [("error", "it is off"), ("silent", "without a word"), ("failed", "refused")])
def test_a_run_that_goes_wrong_says_why(client, A, folder, mode, words):
    (folder / "mode").write_text(mode)
    assert words in do_task(client, A, start(client, A), status="failed")["error"]


def test_a_run_is_stopped_through_the_scraper_and_ends_by_itself(client, A, folder, monkeypatch):
    (folder / "mode").write_text("slow")
    number = start(client, A)
    original = tasks.Run.say

    def say(self, message, *more):
        with Session(get_engine()) as s:  # a person presses Stop as soon as the first request was made
            if "request" in message:
                s.get(Task, number).cancel_requested = True
                s.commit()
        return original(self, message, *more)

    monkeypatch.setattr(tasks.Run, "say", say)
    do_task(client, A, number, status="cancelled")
    assert [a["args"][0] for a in asked(folder)] == ["scrape", "stop"]
    assert client.get(f"/api/stores/runs/{number}/log", headers=A).json()["lines"][-1]["status"] == "stopped"


def test_a_restarted_dashboard_goes_on_following_the_run_that_still_goes_on(client, A, folder):
    number = start(client, A)
    log = get_storage().root / "scraper" / f"{number}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    said = [{"event": "start", "store": "habitt"}, {"event": "request", "number": 9},
            {"event": "end", "status": "success", "counts": {"products": 5}, "notes": [], "requests": 9}]  # fmt: skip
    log.write_text("\n".join(json.dumps(x) for x in said[:2]) + "\n", encoding="utf-8")

    class Later:  # it ends while we read
        def __init__(self):
            self.n = 0

        def __call__(self, seconds):
            self.n += 1
            if self.n == 2:
                with log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(said[2]) + "\n")

    tasks.run_next(get_engine(), get_storage(), sleep=Later())
    task = client.get(f"/api/tasks/{number}", headers=A).json()
    assert task["status"] == "done" and "9 request(s)" in task["message"]
    assert not (folder / "asked.jsonl").exists()  # no second program was started


def test_unknown_stores_ways_and_folders_are_refused(client, A, folder):
    for store in ("own", "nowhere", "..%5Cx", "--all"):
        assert client.post(f"/api/stores/{store}/run", headers=A, json={"way": "known"}).status_code in (404, 405), store
    assert client.post("/api/stores/habitt/run", headers=A, json={"way": "--limit 5"}).status_code == 422
    for wrong in ("scraper", str(folder / "src"), r"\\other-computer\share\scraper", "//other/share"):
        answer = client.put("/api/settings/scraper_folder", headers=A, json={"value": wrong})
        assert answer.status_code == 422, wrong
    assert client.put("/api/settings/backup_folder", headers=A, json={"value": r"\\other-computer\share"}).status_code == 422


def test_the_scrapers_own_check(client, A, folder):
    assert client.get("/api/stores/doctor", headers=A).json()["findings"][0]["text"] == "fine"


# ------------------------------------------------------------------------------ every day


def test_the_daily_run_once_a_day_and_made_up_for_when_the_computer_was_off(client, A, folder):
    client.put("/api/settings/prices_every_day", headers=A, json={"value": {"on": True, "at": "03:30", "stores": ["habitt"]}})

    def at(day, hour, minute=0):
        return datetime(2026, 12, day, hour, minute).astimezone()

    with Session(get_engine()) as s:
        assert stores.start_due(s, at(29, 3, 29)) == 0
        assert stores.start_due(s, at(29, 3, 30)) == 1
        assert stores.start_due(s, at(29, 3, 31)) == 0 and stores.start_due(s, at(29, 9)) == 0
        s.commit()
        task = s.query(Task).one()
        assert task.params["way"] == "known" and task.created_by == "every day"
        task.status = "done"
        s.commit()
        assert stores.start_due(s, at(29, 10)) == 0  # done for today
        assert stores.due(s, at(30, 16)) == []  # switched on in the evening: not any more
        assert stores.due(s, at(30, 15, 30)) == ["habitt"]
    client.put("/api/settings/prices_every_day", headers=A, json={"value": {"on": False, "at": "03:30", "stores": ["habitt"]}})
    with Session(get_engine()) as s:
        assert stores.due(s, at(30, 4)) == []


# ------------------------------------------------------------------------------ held products


@pytest.fixture
def waiting(make_product, db):
    small, other = make_product(title="Cooper Sofa"), make_product(title="Billy Sofa")
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET needs_review = true, review_reasons = '{dimension_implausible:width}', "
                          "attributes = CAST(:a AS jsonb) WHERE id = :i"),
                     {"i": small["id"], "a": json.dumps({"spec": {"Dimensions": "32 W | 28.5 L", "Colour": "Red"}})})  # fmt: skip
        conn.execute(text("UPDATE public.products SET needs_review = true, review_reasons = '{change_held:price}', "
                          "attributes = CAST(:a AS jsonb) WHERE id = :i"),
                     {"i": other["id"], "a": json.dumps({"held": {"price": {"old": "1000.00", "new": "99.00", "since": "2026-12-28T00:00:00+00:00",
                                                                            "old_seen": "2026-12-20T08:00:00+00:00"}}})})  # fmt: skip
    return small["id"], other["id"]


def test_what_is_held_and_how_it_is_settled(client, A, waiting, folder):
    small, other = waiting
    with get_engine().begin() as conn:
        for n in range(7):
            conn.execute(text("INSERT INTO public.scrape_runs (store_id, started_at, status, urls_found) VALUES (1, now(), 'success', :n)"), {"n": n})
    [store] = client.get("/api/stores", headers=A).json()["stores"]
    assert (store["slug"], store["products"], store["clean"]) == ("habitt", 2, 0)
    assert [r["found"] for r in store["runs"]] == [6, 5, 4, 3, 2]  # the last five, the latest first
    assert {(h["code"], h["count"]) for h in store["held"]} == {("dimension_implausible", 1), ("change_held", 1)}
    size = client.get("/api/stores/held?code=dimension_implausible&store=habitt", headers=A).json()
    assert (size["fix"], size["total"]) == ("size", 1) and size["items"][0]["page_says"] == {"Dimensions": "32 W | 28.5 L"}
    saved = client.patch(f"/api/products/{small}", headers=A, json={"version": 0, "changes": {"size": {"width": "32 in", "depth": "28.5 in", "height": "30 in"}}})
    assert saved.status_code == 200
    assert client.get("/api/stores/held?code=dimension_implausible", headers=A).json()["total"] == 0
    change = client.get("/api/stores/held?code=change_held", headers=A).json()
    assert change["fix"] == "change" and change["items"][0]["changes"][0]["new"] == "99.00"
    answer = client.post(f"/api/products/{other}/held-change", headers=A, json={"what": "price", "accept": True})
    assert answer.status_code == 200 and asked(folder)[-1]["args"] == ["accept-change", str(other), "--what", "price"]
    assert client.post(f"/api/products/{other}/held-change", headers=A, json={"what": "price; rm", "accept": True}).status_code == 422


def test_a_held_price_is_not_as_of_today(client, A, waiting):
    assert client.get(f"/api/products/{waiting[1]}", headers=A).json()["price_checked_at"].startswith("2026-12-20T08:00")


def test_a_refused_price_leaves_ours_with_the_day_it_was_seen(client, A, make_product, db):
    product = make_product()["id"]
    with db.begin() as conn:
        conn.execute(text("UPDATE public.products SET last_scraped_at = now(), attributes = :a WHERE id = :i"),
                     {"i": product, "a": json.dumps({"refused": {"price": "99"}, "price_seen": "2026-12-01T08:00:00+00:00"})})  # fmt: skip
    assert client.get(f"/api/products/{product}", headers=A).json()["price_checked_at"].startswith("2026-12-01T08:00")


# ------------------------------------------------------------------------------ sizes in a picture


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("76.8 inches", ("195.1", None)), ('31"', ("78.7", None)), ("W: 85.2 in", ("216.4", None)), ("216 cm W", ("216.0", None)),
        ("6'6\"", ("198.1", None)), ("76.8", (None, "76.8")), ("H 30", (None, "30")), ("73,5 D", (None, "73.5")),
        ("King Size", (None, None)), ("78 x 72", (None, None)), ("2026-12", (None, None)),
    ],
)  # fmt: skip
def test_what_a_drawn_number_means(said, expected):
    assert read_sizes.meaning(said) == expected


def test_numbers_are_found_where_they_are_and_nothing_is_decided(client, A, make_product):
    import io

    img = Image.new("RGB", (1200, 900), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=54)
    draw.text((420, 60), "76.8 inches", fill="black", font=font)
    draw.text((60, 420), "31.2 inches", fill="black", font=font)
    draw.text((500, 800), "Jack", fill="black", font=font)
    data = io.BytesIO()
    img.save(data, "PNG")
    product = make_product()["id"]
    picture = client.post(f"/api/products/{product}/pictures", headers=A, files={"file": ("a.png", data.getvalue())}).json()["id"]
    found = client.get(f"/api/pictures/{picture}/sizes", headers=A).json()["found"]
    assert [f["cm"] for f in found] == ["195.1", "79.2"]
    assert found[0]["box"][0] == pytest.approx(420 / 1200, abs=0.03) and found[1]["box"][1] == pytest.approx(430 / 900, abs=0.05)
    assert client.get(f"/api/products/{product}", headers=A).json()["dimensions"]["width_cm"] == 119.4  # as it was
