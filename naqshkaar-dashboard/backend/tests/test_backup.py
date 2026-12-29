"""The backup of the catalogue: PostgreSQL's own program, played by the test. The password never becomes visible."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from helpers import do_task
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.services import options, upkeep

GOOD = b"PGDMP" + b"\x00" * 200


@pytest.fixture
def world(client, monkeypatch, tmp_path):
    """Docker with a database in it, unless the test says otherwise."""
    seen = SimpleNamespace(calls=[], env=[], docker=True, pg_dump=False, data=GOOD, fail=None, folder=tmp_path / "copies")

    def run(command, **how):
        seen.calls.append(command)
        seen.env.append(how["env"])
        assert "shell" not in how
        if seen.fail and seen.fail in command:
            return SimpleNamespace(returncode=1, stdout="", stderr="could not connect to server")
        if command[:2] == ["docker", "ps"]:
            return SimpleNamespace(returncode=0, stdout="the-database\n" if seen.docker == "named" or seen.docker is True else "", stderr="")
        if command[:2] == ["docker", "cp"]:
            Path(command[-1]).write_bytes(seen.data)
        if command[0] == "pg_dump":
            Path(command[-1]).write_bytes(seen.data)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(upkeep.shutil, "which", lambda name: name if getattr(seen, name) else None)
    with Session(get_engine()) as db:
        options.put(db, "backup_folder", str(seen.folder), "test")
        db.commit()
    return seen


def back_up(client, headers, status="done"):
    answer = client.post("/api/backups", headers=headers)
    assert answer.status_code == 201, answer.text
    return do_task(client, headers, answer.json()["id"], status)


def test_the_copy_is_made_in_the_databases_own_container_and_checked(client, A, world):
    done = back_up(client, A)
    (copy,) = world.folder.iterdir()
    assert copy.read_bytes() == GOOD and upkeep._NAME.match(copy.name) and done["result"]["name"] == copy.name
    dump, cp, rm = world.calls[1:]
    assert dump[:5] == ["docker", "exec", "-e", "PGPASSWORD", "the-database"] and dump[5:7] == ["pg_dump", "-Fc"]
    assert cp[:2] == ["docker", "cp"] and rm[-2:] == ["-f", f"/tmp/{copy.name}"]  # nothing stays in the container


def test_the_password_goes_through_the_environment_and_never_into_a_command(client, A, world, monkeypatch):
    from sqlalchemy.engine import make_url

    real, secret = get_settings(), "an-odd-secret-7Q"
    url = make_url(real.database_url).set(password=secret).render_as_string(hide_password=False)
    monkeypatch.setattr(upkeep, "get_settings", lambda: real.model_copy(update={"database_url": url}))
    done = back_up(client, A)
    assert not any(secret in part for command in world.calls for part in command) and secret not in str(done)
    assert [env.get("PGPASSWORD") for env in world.env].count(secret) == 1  # the one program that needs it


def test_without_docker_the_computers_own_pg_dump_is_used(client, A, world):
    world.docker, world.pg_dump = False, True
    back_up(client, A)
    (command,) = world.calls
    assert command[0] == "pg_dump" and command[-2] == "-f"


def test_with_neither_it_says_so(client, A, world):
    world.docker = False
    assert "neither Docker nor pg_dump" in back_up(client, A, "failed")["error"]
    assert list(world.folder.iterdir()) == []


@pytest.mark.parametrize("data", [b"", b"PGDM", b"<html>an error page</html>"])
def test_a_damaged_copy_is_never_kept(client, A, world, data):
    world.data = data
    assert "damaged" in back_up(client, A, "failed")["error"]
    assert list(world.folder.iterdir()) == []


def test_a_copy_that_fails_half_way_leaves_nothing_in_the_container_or_the_folder(client, A, world):
    world.fail = "cp"
    assert "could not connect" in back_up(client, A, "failed")["error"]
    assert world.calls[-1][:2] == ["docker", "exec"] and "rm" in world.calls[-1]
    assert list(world.folder.iterdir()) == []


def test_only_copies_are_listed_newest_first(world):
    import os

    world.folder.mkdir()
    for n, name in enumerate(("catalogue-20261201-010101.dump", "catalogue-20261202-010101.dump", "notes.txt", "x.dump.part")):
        (world.folder / name).write_bytes(b"x" * (n + 1))
        os.utime(world.folder / name, (1_800_000_000 + n, 1_800_000_000 + n))
    assert [b["name"] for b in upkeep.backups(world.folder)] == ["catalogue-20261202-010101.dump", "catalogue-20261201-010101.dump"]
    assert upkeep.backups(world.folder / "nowhere") == []
