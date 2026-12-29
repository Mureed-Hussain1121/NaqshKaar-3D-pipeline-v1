"""What a person sets on the Settings page, with what holds until they do. Never a key or a password: those stay in
backend/.env."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from naqshkaar_dashboard.config import BACKEND_ROOT, get_settings
from naqshkaar_dashboard.models import Setting
from naqshkaar_dashboard.services import history
from naqshkaar_dashboard.services.jobs import JobError

# How a model is made, by the name a person chooses. {} = the engine's own settings (Settings of the engine, gpu-test).
PRESETS = {
    "fast": {"label": "Fast", "params": {"pipeline_type": "512", "rough_shapes": 4, "texture_size": 2048}},
    "normal": {"label": "Normal", "params": {}},
    "best": {"label": "Best", "params": {"pipeline_type": "1536_cascade", "rough_shapes": 12, "ss_steps": 22,
                                         "shape_steps": 22, "tex_steps": 22, "texture_size": 4096}},
}  # fmt: skip
_PARAMS = {"pipeline_type", "rough_shapes", "texture_size", "decimation_target", "max_num_tokens", "ss_steps", "ss_guidance",
           "shape_steps", "shape_guidance", "tex_steps", "tex_guidance", "seed", "delay_seconds"}  # fmt: skip


def _presets(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(PRESETS):
        raise JobError("The three qualities are fast, normal and best")
    out = {}
    for name, preset in value.items():
        params = preset.get("params") if isinstance(preset, dict) else None
        if not isinstance(params, dict) or not set(params) <= _PARAMS or any(isinstance(v, dict | list) for v in params.values()):
            raise JobError(f"The settings of “{name}” are not right. Known: {', '.join(sorted(_PARAMS))}")
        out[name] = {"label": PRESETS[name]["label"], "params": params}
    return out


def _on_this_computer(folder: Path) -> bool:
    """Not a folder of another computer: a program is started from it, or our database is written into it."""
    return folder.is_absolute() and not str(folder).startswith(("\\\\", "//"))


def _folder(value: Any) -> str:
    folder = Path(str(value or ""))
    if not _on_this_computer(folder) or not (folder / "src" / "catalogue" / "cli.py").is_file():
        raise JobError("This is not the scraper's folder: it has src\\catalogue\\cli.py in it")
    return str(folder)


def _backup_folder(value: Any) -> str:
    folder = Path(str(value or ""))
    if not _on_this_computer(folder) or folder.exists() and not folder.is_dir():
        raise JobError("Give a whole path of a folder, like D:\\naqshkaar-backups")
    return str(folder)


def _schedule(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise JobError("A time of the day and which stores")
    at = str(value.get("at") or "")
    stores = value.get("stores") or []
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise JobError("The time is like 03:30")
    if not isinstance(stores, list) or not all(isinstance(s, str) and re.fullmatch(r"[a-z0-9_-]{1,40}", s) for s in stores):
        raise JobError("Choose the stores")
    return {"on": value.get("on") is True, "at": at, "stores": sorted(set(stores))}


def _way(value: Any) -> str:
    if value not in ("cycle", "route"):
        raise JobError("Several pictures are used by cycle or by route")
    return value


DEFAULTS: dict[str, tuple[Callable[[], Any], Callable[[Any], Any]]] = {
    "presets": (lambda: PRESETS, _presets),
    "scraper_folder": (lambda: str(BACKEND_ROOT.parents[2] / "Naqshkaar-Catalogue-Scapper-v1"), _folder),
    "backup_folder": (lambda: str(get_settings().data_dir / "backups"), _backup_folder),
    "prices_every_day": (lambda: {"on": False, "at": "03:30", "stores": []}, _schedule),
    "several_pictures": (lambda: "cycle", _way),
}


def get(db: Session, name: str) -> Any:
    row = db.get(Setting, name)
    return DEFAULTS[name][0]() if row is None else row.value


def put(db: Session, name: str, value: Any, by: str) -> Any:
    if name not in DEFAULTS:
        raise JobError(f"There is no setting “{name}”", 404)
    value, before = DEFAULTS[name][1](value), get(db, name)
    row = db.get(Setting, name)
    if row is None:
        db.add(Setting(name=name, value=value, updated_by=by))
    else:
        row.value, row.updated_by = value, by
    db.flush()
    if before != value:
        history.note(db, by, "setting", ref=name, before=before, after=value)
    return value


def everything(db: Session) -> dict[str, Any]:
    return {name: get(db, name) for name in DEFAULTS}
