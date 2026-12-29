"""Looking after the dashboard itself: how much room its files take, what can go, backups, and whether everything it needs
is there."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from naqshkaar_dashboard import machine, scraper, webmodel
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import Asset, JobInput, ProductPicture
from naqshkaar_dashboard.services import dress, history, jobs, options, tasks
from naqshkaar_dashboard.services.jobs import JobError, now_utc
from naqshkaar_dashboard.storage import Storage

FOLDERS = {
    "assets": "Models", "pictures": "Pictures of the products", "cutouts": "Cut-outs", "masks": "Outlines of the cut-outs",
    "inputs": "Pictures given to old jobs", "models": "The cut-out model itself", "gpu-test": "Sheets of the GPU test",
    "backups": "Backups",
}  # fmt: skip
NEW = timedelta(hours=1)  # a file this young may belong to work that is not saved yet


def _files(root: Path) -> Iterator[tuple[Path, os.stat_result]]:
    for folder, _, names in os.walk(root):
        for name in names:
            path = Path(folder) / name
            try:
                yield path, path.stat()
            except OSError:
                continue


def storage_report(storage: Storage) -> list[dict[str, Any]]:
    out = []
    for name, label in FOLDERS.items():
        found = list(_files(storage.root / name))
        out.append({"kind": name, "label": label, "files": len(found), "bytes": sum(s.st_size for _, s in found)})
    return out


def _needed(db: Session) -> set[str]:
    """Every file a row points to, in the bin or not."""
    everything = {"include_deleted": True}
    used: set[str] = set()
    for column in (Asset.glb_path, Asset.fit_path, Asset.web_path, Asset.worker_web_path, ProductPicture.stored_path,
                   ProductPicture.cutout_path, ProductPicture.mask_path, JobInput.stored_path):  # fmt: skip
        used |= {p for p in db.scalars(select(column).execution_options(**everything)) if p}
    used |= {f"assets/{i}.photo.webp" for i in db.scalars(select(Asset.id).execution_options(**everything))}
    # a dressed bed needs its file without the bedding too: to change the bedding, or take it off
    dressed = select(Asset).where(Asset.bedding.is_not(None)).execution_options(**everything)
    used |= {dress.bare_path(asset) for asset in db.scalars(dressed)}
    return used


def can_go(db: Session, storage: Storage) -> list[dict[str, Any]]:
    """What takes room and nobody needs. Only files whose loss changes nothing: each can be made again, or belongs to
    nothing. Originals, chosen pictures and everything in the bin are never here."""
    used, now = _needed(db), now_utc().timestamp()
    old = lambda s: now - s.st_mtime > NEW.total_seconds()  # noqa: E731
    orphans, raw, unfinished = [], [], []
    for name in ("assets", "pictures", "cutouts", "masks", "inputs"):
        for path, stat in _files(storage.root / name):
            rel = path.relative_to(storage.root).as_posix()
            if path.name.startswith(".tmp-"):
                if old(stat):
                    unfinished.append((rel, stat.st_size))
            elif rel.startswith("masks/raw/"):
                raw.append((rel, stat.st_size))
            elif rel not in used and old(stat):
                orphans.append((rel, stat.st_size))
    rejected = []
    for asset in db.scalars(select(Asset).where(Asset.status == "rejected")):
        for path in (asset.fit_path, asset.web_path, asset.worker_web_path):
            if path and storage.exists(path):
                rejected.append((path, storage.path(path).stat().st_size))
    groups = (
        ("orphans", "Files that belong to nothing any more", orphans),
        ("unfinished", "Files that were never finished", unfinished),
        ("rejected", "The fitted copies of rejected models (the generated file stays)", rejected),
        ("raw", "The background remover's rough outlines (made again when needed, 35 seconds each)", raw),
    )
    return [
        {"code": code, "label": label, "files": len(found), "bytes": sum(b for _, b in found), "paths": [p for p, _ in found]}
        for code, label, found in groups
    ]


def free(db: Session, storage: Storage, codes: list[str], by: str) -> dict[str, int]:
    """Delete these groups. The list is made again now: what became needed since stays."""
    count = size = 0
    for group in can_go(db, storage):
        if group["code"] not in codes:
            continue
        if group["code"] == "rejected":
            for asset in db.scalars(select(Asset).where(Asset.status == "rejected")):
                asset.fit_path = asset.web_path = asset.worker_web_path = asset.web_version = None
            db.commit()
        for path in group["paths"]:
            storage.path(path).unlink(missing_ok=True)
        count, size = count + group["files"], size + group["bytes"]
    history.note(db, by, "freed", after={"groups": codes, "files": count, "bytes": size})
    db.commit()
    return {"files": count, "bytes": size}


# ------------------------------------------------------------------------------ backups

_NAME = re.compile(r"^catalogue-\d{8}-\d{6}\.dump$")


def backup_folder(db: Session) -> Path:
    return Path(options.get(db, "backup_folder"))


def backups(folder: Path) -> list[dict[str, Any]]:
    if not folder.is_dir():
        return []
    found = [p for p in folder.iterdir() if p.is_file() and p.suffix == ".dump"]
    return [
        {"name": p.name, "bytes": p.stat().st_size, "at": datetime.fromtimestamp(p.stat().st_mtime).astimezone().isoformat()}
        for p in sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
    ]


def _run(command: list[str], secret: dict[str, str] | None = None) -> str:
    """A fixed program, no shell; a password goes through the environment, never into the list of processes."""
    done = subprocess.run(  # noqa: S603
        command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, env={**os.environ, **(secret or {})}
    )
    if done.returncode != 0:
        raise tasks.Problem((done.stderr.strip() or "the program failed")[-600:])
    return done.stdout.strip()


def _container(port: int) -> str | None:
    """The Docker container that answers on the database's port of this computer."""
    if shutil.which("docker") is None:
        return None
    try:
        names = _run(["docker", "ps", "--filter", f"publish={port}", "--format", "{{.Names}}"]).split()
    except (tasks.Problem, subprocess.TimeoutExpired):
        return None
    return names[0] if names else None


@tasks.handler("backup")
def back_up(run: tasks.Run) -> str:
    """One file with the whole catalogue database: the scraper's tables and ours. With PostgreSQL's own program, in the
    container the database runs in or on this computer. Pictures and models are files in DATA_DIR: copy that folder."""
    url = make_url(get_settings().database_url)
    with tasks.session_scope(run.engine) as db:
        folder = backup_folder(db)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"catalogue-{datetime.now():%Y%m%d-%H%M%S}.dump"
    target, partial = folder / name, folder / f"{name}.part"
    run.say("Copying the database", 1, 3)
    container = _container(url.port or 5432) if url.host in ("127.0.0.1", "localhost") else None
    secret = {"PGPASSWORD": url.password or ""}
    try:
        if container:
            inside = f"/tmp/{name}"  # noqa: S108 - inside the container
            _run(["docker", "exec", "-e", "PGPASSWORD", container, "pg_dump", "-Fc", "-U", url.username or "", "-d", url.database or "",
                  "-f", inside], secret)  # fmt: skip
            try:
                _run(["docker", "cp", f"{container}:{inside}", str(partial)])
            finally:
                _run(["docker", "exec", container, "rm", "-f", inside])
        elif shutil.which("pg_dump"):
            _run(["pg_dump", "-Fc", "-h", url.host or "", "-p", str(url.port or 5432), "-U", url.username or "", "-d", url.database or "",
                  "-f", str(partial)], secret)  # fmt: skip
        else:
            raise tasks.Problem("There is neither Docker nor pg_dump on this computer to make the copy with")
        run.say("Checking the copy", 2, 3)
        with partial.open("rb") as fh:
            if fh.read(5) != b"PGDMP":
                raise tasks.Problem("The copy is damaged; nothing was kept")
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    with tasks.session_scope(run.engine) as db:
        history.note(db, run.by, "backup", ref=name, after={"bytes": target.stat().st_size})
    run.result = {"name": name, "bytes": target.stat().st_size}
    return f"{name}, {target.stat().st_size / 1024**2:.1f} MB"


# ------------------------------------------------------------------------------ health


def health(db: Session, storage: Storage, supabase: Any) -> list[dict[str, Any]]:
    """Everything the dashboard needs, each with what to do when it is missing. No secret is ever part of an answer."""
    s, out = get_settings(), []

    def add(code: str, label: str, ok: bool | None, message: str) -> None:
        out.append({"code": code, "label": label, "ok": ok, "message": message})

    problems = scraper.verify_contract(db.connection())
    version = db.execute(text("SELECT version_num FROM studio.alembic_version")).scalar()
    add("database", "Database", not problems, "; ".join(problems) or f"Connected, version {version}")
    if not supabase.configured:
        add("supabase", "Supabase", False, "No key in backend/.env: nothing can be published")
    else:
        try:
            supabase.sample_row()
            add("supabase", "Supabase", True, "Reached")
        except Exception as exc:  # noqa: BLE001 - whatever it is, it is the answer
            add("supabase", "Supabase", False, str(exc)[:200])
    missing = webmodel.missing()
    add("model_tool", "Model tool", missing is None, missing or f"Version {webmodel.version()}")
    has = s.cutout_model.is_file()
    add("cutout", "Background remover", has, "Ready" if has else "Run: naqshkaar-dashboard get-cutout-model")
    from naqshkaar_dashboard import segment

    add("segment", "Click the object", None if not segment.installed() else True,
        "Ready" if segment.installed() else "Optional. To add it: naqshkaar-dashboard get-click-model")  # fmt: skip
    free_disk, total_disk = machine.disk_gb(storage.root)
    add("disk", "Disk", free_disk >= 5, f"{free_disk:.0f} of {total_disk:.0f} GB free")
    memory = machine.memory_gb()
    if memory:
        add("memory", "Memory", memory[0] >= 1.0, f"{memory[0]:.1f} of {memory[1]:.1f} GB free"
            + ("" if memory[0] >= s.cutout_free_gb else f"; removing a background waits until {s.cutout_free_gb:.1f} GB are"))  # fmt: skip
    workers = jobs.online_workers(db)
    add("gpu", "GPU computer", bool(workers), ", ".join(w.gpu_name or w.id for w in workers) or "Not connected: jobs wait for it")
    app = s.app_repo / "backend" / "app" / "ingestion" / "glb.py"
    add("app", "The app's own check", app.is_file(), "Found" if app.is_file() else f"The app's repository is not at {s.app_repo}")
    return out


def make_key(db: Session, name: str, scope: str, by: str) -> tuple[Any, str]:
    """A new key: the row, and the key itself, which is shown once and never kept."""
    from naqshkaar_dashboard.models import KEY_SCOPES, ApiKey
    from naqshkaar_dashboard.security import display_prefix, generate_key, hash_key

    name = " ".join(name.split())[:80]
    if not name or scope not in KEY_SCOPES:
        raise JobError("A key needs a name, and is for a person (admin) or a GPU computer (worker)")
    key = generate_key()
    row = ApiKey(name=name, scope=scope, prefix=display_prefix(key), key_hash=hash_key(key))
    db.add(row)
    db.flush()
    history.note(db, by, "key_made", ref=row.id, title=name, after=scope)
    return row, key
