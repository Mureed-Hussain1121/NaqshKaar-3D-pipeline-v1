"""Command line: seed, keys, db-check."""

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from naqshkaar_dashboard import seeds
from naqshkaar_dashboard.cli import main
from naqshkaar_dashboard.models import ApiKey, GenerationEngine
from naqshkaar_dashboard.security import hash_key


def run(capsys, *argv) -> tuple[int, str]:
    with pytest.raises(SystemExit) as exit_info:
        main(list(argv))
    return exit_info.value.code, capsys.readouterr().out


def test_seed_adds_nothing_twice_and_never_overwrites_an_edited_engine(env, db, capsys):
    with db.begin() as conn:
        conn.execute(text("UPDATE studio.engines SET max_input_images = 3 WHERE code = 'trellis2'"))
        conn.execute(text("DELETE FROM studio.engines WHERE code = 'mock'"))
    code, out = run(capsys, "seed")
    assert code == 0 and "Engines added: mock" in out
    code, out = run(capsys, "seed")
    assert "none changed" in out
    with db.connect() as conn:
        assert (
            conn.execute(
                text("SELECT max_input_images FROM studio.engines WHERE code='trellis2'")
            ).scalar()
            == 3
        )


def test_seed_brings_an_engine_with_the_former_settings_up_to_date_and_leaves_an_edited_one(env, db, capsys):
    was = seeds.FORMER["trellis2"][0]
    with Session(db) as s:
        row = s.get(GenerationEngine, "trellis2")
        for name, value in was.items():
            setattr(row, name, value)
        s.commit()
    _, out = run(capsys, "seed")
    assert "brought up to date" in out and "trellis2" in out
    with Session(db) as s:
        row = s.get(GenerationEngine, "trellis2")
        assert row.default_params["pipeline_type"] == "1024_cascade" and row.default_params["texture_size"] == 4096
        assert row.default_params["several_pictures"] is None  # an experiment: off
        row.default_params = {**was["default_params"], "texture_size": 1024}  # edited by a person
        row.min_vram_gb, row.notes = was["min_vram_gb"], was["notes"]
        s.commit()
    _, out = run(capsys, "seed")
    assert "none changed" in out
    with Session(db) as s:
        assert s.get(GenerationEngine, "trellis2").default_params["texture_size"] == 1024


def test_a_created_key_is_printed_once_and_stored_only_as_a_hash(env, db, capsys):
    code, out = run(capsys, "create-key", "lab gpu", "--scope", "worker")
    key = next(word for word in out.split() if word.startswith("nqk_"))
    with Session(db) as s:
        row = s.query(ApiKey).one()
        assert (row.name, row.scope, row.key_hash) == ("lab gpu", "worker", hash_key(key))
    assert key not in run(capsys, "list-keys")[1]


def test_a_revoked_key_is_shown_as_revoked(env, db, capsys):
    run(capsys, "create-key", "old", "--scope", "admin")
    assert run(capsys, "revoke-key", "1")[0] == 0
    assert "revoked" in run(capsys, "list-keys")[1]
    assert run(capsys, "revoke-key", "99")[0] == 2


def test_db_check_reports_everything_needed_to_start(env, db, capsys):
    code, out = run(capsys, "db-check")
    assert code == 0
    for words in ("connected", "Studio migration: 0007", "Scraper tables: OK",
                  "Engines: trellis2, trellis, mock", "Workers online: 0"):  # fmt: skip
        assert words in out, out
