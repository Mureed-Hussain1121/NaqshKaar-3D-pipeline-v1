"""Would Naqshkaar accept this model? Asked of Naqshkaar's own code.

The app's `read_glb` and `compare_size` run in the app's own Python, as a separate process: the two repositories share no
imports, and the answer is what the app's sync will say.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from naqshkaar_dashboard.config import get_settings

_ASK = """
import json, sys
from decimal import Decimal
from app.ingestion.glb import GlbInvalid, compare_size, read_glb
path, *size = sys.argv[1:]
try:
    with open(path, "rb") as fh:
        report = read_glb(fh.read())
except GlbInvalid as exc:
    print(json.dumps({"ok": False, "why": str(exc)}))
else:
    found = compare_size(report.bbox, *(Decimal(s) / 100 for s in size))
    print(json.dumps({"ok": found.within_tolerance, "bytes": report.bytes, "box": report.bbox.as_json(),
                      "ratios": {k: str(v) for k, v in found.ratios.items()}}))
"""


@dataclass
class Verdict:
    ok: bool
    message: str
    readable: bool = True  # False: the app cannot open it at all, whatever its size


def _python(repo: Path) -> Path | None:
    for place in (".venv/Scripts/python.exe", ".venv/bin/python"):
        if (repo / place).is_file():
            return repo / place
    return None


def check(glb: Path, width_cm: str, depth_cm: str, height_cm: str) -> Verdict:
    settings = get_settings()
    if settings.app_check == "off":
        return Verdict(True, "not asked")
    repo = settings.app_repo.resolve()
    python = _python(repo)
    if python is None or not (repo / "backend" / "app" / "ingestion" / "glb.py").is_file():
        return Verdict(False, f"Naqshkaar's own check could not run: its repository (with `uv sync` done) is not at {repo}. "
                              "Set APP_REPO in backend/.env.", readable=False)  # fmt: skip
    # only what Python needs: neither this dashboard's keys nor its database go to the other process
    keep = ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
    environment = {k: v for k, v in os.environ.items() if k.upper() in keep}
    done = subprocess.run(  # noqa: S603 - fixed program, no shell
        [str(python), "-c", _ASK, str(glb.resolve()), width_cm, depth_cm, height_cm],
        cwd=repo / "backend", env=environment, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    if done.returncode != 0:
        return Verdict(False, f"Naqshkaar's own check stopped: {done.stderr.strip()[-300:]}", readable=False)
    answer = json.loads(done.stdout)
    if answer["ok"]:
        return Verdict(True, "Naqshkaar accepts the file")
    why = answer.get("why")
    return Verdict(False, "Naqshkaar would refuse this file: " + (why or f"size ratios {answer['ratios']}"), readable=not why)
