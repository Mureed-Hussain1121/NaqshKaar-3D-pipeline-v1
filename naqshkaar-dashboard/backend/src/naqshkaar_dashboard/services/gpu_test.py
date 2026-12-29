"""The first day on the GPU: five settings, one change at a time, on the same eight products.

    memory   one product with step a's settings: does it fit into this computer at all?
    a        the 1024 pipeline with its own number of steps, one rough shape
    b        twelve rough shapes, the one whose proportions fit best is finished
    c        22 steps instead of 12
    d        the 1536 pipeline
    e        several pictures of the product at once

    several  (on its own, after the others) products with at least two good photos: one photo, "cycle" and "route"

Each step is the kept settings plus its own change, with the same pictures and the same seed. It is measured against the
step kept last by how well each model covers its photo (photo_match.py), and whether the checks let it through at all; a person looks at the sheet and decides. What was
kept, and the eight products, stand in DATA_DIR/gpu-test.json, so a step that was interrupted simply goes on.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from naqshkaar_dashboard.db import session_scope
from naqshkaar_dashboard.models import ACTIVE_JOB_STATUSES, Asset, GenerationEngine, GenerationJob
from naqshkaar_dashboard.services import assets, flow, jobs, pictures
from naqshkaar_dashboard.services.sheet import GREY, INK, RED, _font, _wrap
from naqshkaar_dashboard.storage import Storage

BASE = {"seed": 1, "pipeline_type": "1024_cascade", "rough_shapes": 1, "ss_steps": None, "shape_steps": None,
        "tex_steps": None, "several_pictures": None}  # fmt: skip
STEPS: dict[str, tuple[str, dict[str, Any]]] = {
    "a": ("1024 pipeline, its own steps", {}),
    "b": ("12 rough shapes", {"rough_shapes": 12}),
    "c": ("22 steps", {"ss_steps": 22, "shape_steps": 22, "tex_steps": 22}),
    "d": ("1536 pipeline", {"pipeline_type": "1536_cascade"}),
    "e": ("several pictures at once", {"several_pictures": "join"}),
}
# the three ways the `several` step compares: with the kept settings, the same photos and the same seed
WAYS: dict[str, tuple[str, str | None]] = {
    "several-one": ("one photo", None), "several-cycle": ("in turn (cycle)", "cycle"), "several-route": ("best view (route)", "route"),
}  # fmt: skip
SEVERAL_MOST = 6  # products: three models each
SAME = 0.01  # a smaller difference in overlap is no difference
WAITING = ("received", "checking")


class State:
    """Which products, and which steps were kept."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "gpu-test.json"
        found = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}
        self.products: dict[str, int] = found.get("products", {})
        self.kept: list[str] = found.get("kept", [])

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"products": self.products, "kept": self.kept}, indent=1), encoding="utf-8")

    def before(self, step: str) -> str | None:
        """The kept step this one is compared with."""
        kept = [k for k in self.kept if k < step]
        return kept[-1] if kept else None

    def settings(self, step: str | None = None) -> dict[str, Any]:
        """Everything kept so far (before `step`), and the step's own change."""
        out = dict(BASE)
        for name in [k for k in self.kept if step is None or k < step] + ([step] if step else []):
            out.update(STEPS[name][1])
        return out


@dataclass
class Result:
    kind: str
    product_id: int
    title: str
    asset: Asset | None
    trouble: str | None  # why there is no model
    stages: list[dict[str, Any]]
    seconds: float | None

    @property
    def overlap(self) -> float | None:
        return (self.asset.metrics or {}).get("photo_overlap") if self.asset else None

    @property
    def usable(self) -> bool:
        return self.asset is not None and self.asset.status != "needs_correction"

    def peak(self, what: str) -> float | None:
        values = [s[what] for s in self.stages if s.get(what) is not None]
        return max(values) if values else None


def start(db: Session, storage: Storage, state: State, step: str, *, engine_code: str, only_first: bool = False,
          say: Callable[[str], None] = print) -> int:  # fmt: skip
    """Queue what this step still lacks. Returns how many jobs were queued."""
    if not state.products:
        found = flow.calibration(db)
        for kind, product_id, title in found:
            if product_id is None:
                say(f"{kind}: left out, {title}")
        state.products = {kind: product_id for kind, product_id, _ in found if product_id is not None}
        if not state.products:
            raise jobs.JobError("No product is ready: run `naqshkaar-dashboard run --no-queue` first")
    settings, queued = state.settings(step), 0
    for kind, product_id in list(state.products.items())[: 1 if only_first else None]:
        job = _job(db, product_id, step)
        if job is not None and job.status not in ("failed", "cancelled"):
            continue
        try:
            with db.begin_nested():  # one that cannot be queued does not take the others back
                jobs.create_picture_job(db, storage, picture=pictures.chosen(db, product_id), engine_code=engine_code,
                                        candidates=1, params={**settings, "gpu_test": step}, priority=100,
                                        note=f"GPU test {step}: {STEPS[step][0]}")  # fmt: skip
            queued += 1
        except (jobs.JobError, ValueError) as exc:
            say(f"{kind} (#{product_id}): not made, {exc}")
    return queued


def with_several(db: Session, storage: Storage) -> list[tuple[int, list[Any]]]:
    """Products that have at least two photos with a good cut-out: (product, its photos, the chosen one first). From the
    working list, when there is one."""
    out = []
    for f in flow.load(db, flow.selected(db) or flow.everything(db)):
        if f.product["in_stock"] is False or any(i.kind == "size" for i in f.issues):
            continue
        good = [p for p in f.pictures if p.cutout_path and storage.exists(p.cutout_path) and p.mark != "not_this" and not f.problems(p)]
        good.sort(key=lambda p: (not p.chosen, p.mark != "side"))
        if len(good) > 1 and good[0].chosen:
            out.append((f.product["id"], good[: jobs.MAX_PICTURES]))
    return out[:SEVERAL_MOST]


def start_several(db: Session, storage: Storage, state: State, *, engine_code: str, say: Callable[[str], None] = print) -> list[int]:
    """Queue what is still missing. Returns the products, for `results`."""
    found = with_several(db, storage)
    if not found:
        raise jobs.JobError("No product has two photos with a good cut-out: add another side on a product's Pictures page first")
    for product_id, photos in found:
        for step, (what, way) in WAYS.items():
            job = _job(db, product_id, step)
            if job is not None and job.status not in ("failed", "cancelled"):
                continue
            jobs.create_picture_job(
                db, storage, picture=photos[0], more=photos[1:] if way else (), engine_code=engine_code, candidates=1, priority=100,
                params={**state.settings(), "several_pictures": way, "gpu_test": step}, note=f"GPU test: {what}",
            )  # fmt: skip
            say(f"#{product_id}: {what}, {len(photos) if way else 1} photo(s)")
    return [product_id for product_id, _ in found]


def several_state(state: State, product_ids: list[int]) -> State:
    """The same test over these products, for `waiting`, `wait` and `results`."""
    other = State(state.path.parent)
    other.products = {f"#{i}": i for i in product_ids}
    return other


def several_sheet(storage: Storage, found: dict[str, list[Result]]) -> Image.Image:
    """One row for each product: the photo, then the three models from the photo's angle, each with its likeness, time and
    memory. A person decides; nothing is changed by itself."""
    rows = list(zip(*found.values(), strict=True))
    width, row = GAP + 4 * (TILE + GAP), TILE + GAP + 58
    page = Image.new("RGB", (width, 70 + row * len(rows)), "white")
    draw = ImageDraw.Draw(page)
    for n, head in enumerate(["the store's photo", *(WAYS[k][0] for k in found)]):
        draw.text((GAP + n * (TILE + GAP), 24), head, INK, _font(22))
    for n, results_ in enumerate(rows):
        y = 70 + n * row
        photo = next((t for t in (_tile(storage, r, 0) for r in results_) if t), None)
        for column, tile in enumerate([photo, *(_tile(storage, r, 1) for r in results_)]):
            at = (GAP + column * (TILE + GAP), y)
            if tile:
                page.paste(tile, at)
            else:
                draw.rectangle((*at, at[0] + TILE, at[1] + TILE), outline=(200, 200, 200))
        for text_, line in zip(_wrap(draw, results_[0].title, _font(16), TILE, 2), (0, 20), strict=False):
            draw.text((GAP, y + TILE + 6 + line), text_, GREY, _font(16))
        for column, r in enumerate(results_, 1):
            numbers = ", ".join(_numbers(r, None)) if r.asset else (r.trouble or "")
            used = ((r.asset.runtime_meta or {}).get("several_pictures") or {}) if r.asset else {}
            if used.get("why"):
                numbers = f"went on as {used['used']}: too little memory. " + numbers
            for line, text_ in enumerate(_wrap(draw, numbers, _font(15), TILE, 3)):
                draw.text((GAP + column * (TILE + GAP), y + TILE + 6 + 18 * line), text_, INK if r.asset else RED, _font(15))
    return page


def _job(db: Session, product_id: int, step: str) -> GenerationJob | None:
    return db.scalar(
        select(GenerationJob)
        .where(GenerationJob.product_id == product_id, GenerationJob.params["gpu_test"].astext == step)
        .order_by(GenerationJob.created_at.desc())
        .limit(1)
    )


def waiting(db: Session, state: State, step: str) -> list[str]:
    """What is not finished yet, in words."""
    out = []
    for kind, product_id in state.products.items():
        job = _job(db, product_id, step)
        if job is None:
            continue
        if job.status in ACTIVE_JOB_STATUSES:
            out.append(f"{kind} {job.status}" + (f" {job.progress:.0f}%" if job.progress else ""))
        elif any(a.status in WAITING for a in job.assets) or job.status == "uploaded":
            out.append(f"{kind} being checked")
    return out


def wait(engine: Engine, state: State, step: str, *, say: Callable[[str], None] = print,
         sleep: Callable[[float], None] = time.sleep, every: float = 15.0) -> None:  # fmt: skip
    """Until every job of this step is finished and its model checked. The dashboard's server does the work."""
    last = None
    while True:
        with session_scope(engine) as db:
            left = waiting(db, state, step)
            alone = bool(left) and not jobs.online_workers(db)
        if not left:
            return
        now = f"{len(left)} to go: {', '.join(left)}" + (" (no worker is online)" if alone else "")
        if now != last:
            say(now)
            last = now
        sleep(every)


def results(db: Session, state: State, step: str) -> list[Result]:
    out = []
    for kind, product_id in state.products.items():
        job = _job(db, product_id, step)
        asset = job.asset if job else None
        product = jobs.get_product(db, product_id)
        trouble = None if asset else "was not made" if job is None else (job.error_message or f"the job was {job.status}")
        meta = (asset.runtime_meta if asset else None) or {}
        out.append(Result(kind, product_id, product["title"] if product else "?", asset, trouble, meta.get("stages") or [],
                          meta.get("seconds")))  # fmt: skip
    return out


def verdicts(now: list[Result], before: list[Result] | None) -> list[str | None]:
    """better / worse / same for each product; None where one of the two has no number."""
    if before is None:
        return [None] * len(now)
    earlier = {r.product_id: r for r in before}
    out: list[str | None] = []
    for r in now:
        old = earlier.get(r.product_id)
        if r.overlap is None and old is not None and old.overlap is not None and r.trouble:
            out.append("worse")  # it could be made before and cannot any more
        elif r.overlap is None or old is None or old.overlap is None:
            out.append(None)
        elif r.usable != old.usable:  # stretched too far, or in pieces: its outline does not matter then
            out.append("better" if r.usable else "worse")
        else:
            change = r.overlap - old.overlap
            out.append("same" if abs(change) < SAME else "better" if change > 0 else "worse")
    return out


def better_on_most(found: list[str | None]) -> bool:
    return found.count("better") > len(found) / 2


def memory_report(result: Result) -> list[str]:
    """The stages of one model, and whether this computer has room to spare."""
    if result.asset is None:
        return [f"No model: {result.trouble}"]
    if not result.stages:
        return ["The worker sent no memory figures: is it version 2.1.0 or later?"]
    lines = [f"{'stage':<24}{'seconds':>9}{'RAM GB':>9}{'free GB':>9}{'VRAM GB':>9}"]
    for s in result.stages:
        numbers = (s.get("seconds"), s.get("peak_ram_gb"), s.get("least_free_ram_gb"), s.get("peak_vram_gb"))
        lines.append(f"{s['stage'][:23]:<24}" + "".join(f"{'-' if n is None else f'{n:.1f}':>9}" for n in numbers))
    free = [s["least_free_ram_gb"] for s in result.stages if s.get("least_free_ram_gb") is not None]
    if free and min(free) < 1.5:
        lines.append(f"Main memory got down to {min(free):.1f} GB free. Give Docker more (.wslconfig) before step a.")
    elif free:
        lines.append(f"At least {min(free):.1f} GB of main memory stayed free. Go on with step a.")
    return lines


TILE, GAP = 360, 14


def sheet(storage: Storage, state: State, step: str, now: list[Result], before: list[Result] | None) -> Image.Image:
    """One row for each product: the photo, the kept step's model from the photo's angle, and this step's."""
    columns = 3 if before else 2
    width, row = GAP + columns * (TILE + GAP) + 330, TILE + GAP
    page = Image.new("RGB", (width, 70 + row * len(now)), "white")
    draw = ImageDraw.Draw(page)
    kept = state.before(step)
    heads = ["the store's photo", *([f"{kept}: {STEPS[kept][0]}"] if kept and before else []), f"{step}: {STEPS[step][0]}"]
    for n, head in enumerate(heads):
        draw.text((GAP + n * (TILE + GAP), 24), head, INK, _font(22))
    earlier = {r.product_id: r for r in before or []}
    for n, (r, verdict) in enumerate(zip(now, verdicts(now, before), strict=True)):
        y = 70 + n * row
        shown = [r, earlier.get(r.product_id)]
        photo = next((t for t in (_tile(storage, s, 0) for s in shown if s) if t), None)
        tiles = [photo, *([_tile(storage, shown[1], 1)] if before else []), _tile(storage, r, 1)]
        for column, tile in enumerate(tiles):
            at = (GAP + column * (TILE + GAP), y)
            if tile:
                page.paste(tile, at)
            else:
                draw.rectangle((*at, at[0] + TILE, at[1] + TILE), outline=(200, 200, 200))
        left = GAP + columns * (TILE + GAP)
        draw.text((left, y), r.kind, INK, _font(22))
        line = y + 32
        for text in _wrap(draw, r.title, _font(16), 310, 2):
            draw.text((left, line), text, GREY, _font(16))
            line += 20
        for text in _numbers(r, shown[1]):
            draw.text((left, line + 8), text, INK, _font(18))
            line += 24
        if r.trouble:
            for text in _wrap(draw, r.trouble, _font(16), 310, 6):
                draw.text((left, line + 8), text, RED, _font(16))
                line += 20
        if verdict:
            draw.text((left, line + 14), verdict, RED if verdict == "worse" else INK, _font(26))
    return page


def _tile(storage: Storage, result: Result | None, number: int) -> Image.Image | None:
    if result is None or result.asset is None or not result.asset.photo_match:
        return None
    path = assets.photo_picture(result.asset)
    if not storage.exists(path):
        return None
    with Image.open(storage.path(path)) as strip:
        side = strip.height
        return strip.crop((number * side, 0, (number + 1) * side, side)).resize((TILE, TILE), Image.Resampling.LANCZOS)


def _numbers(r: Result, old: Result | None) -> list[str]:
    def pair(name: str, value: float | None, was: float | None, form: str) -> str | None:
        if value is None:
            return None
        return f"{name}: " + (f"{was:{form}} to " if was is not None else "") + f"{value:{form}}"

    a, b = r.asset, old.asset if old else None
    rows = [
        pair("like the photo", r.overlap, old.overlap if old else None, ".0%"),
        pair("stretch", a.distortion if a else None, b.distortion if b else None, ".2f"),
        pair("colour distance", (a.metrics or {}).get("colour_difference") if a else None,
             (b.metrics or {}).get("colour_difference") if b else None, ".0f"),
        pair("seconds", r.seconds, old.seconds if old else None, ".0f"),
        pair("graphics memory GB", r.peak("peak_vram_gb"), old.peak("peak_vram_gb") if old else None, ".1f"),
    ]  # fmt: skip
    return [t for t in rows if t]


def use(db: Session, state: State, engine_code: str) -> dict[str, Any]:
    """Make what was kept the engine's own settings, for every job from now on."""
    if not state.kept:
        raise jobs.JobError("No step was kept yet")
    engine = db.get(GenerationEngine, engine_code)
    if engine is None:
        raise jobs.JobError(f"No engine {engine_code}", 404)
    settings = {k: v for k, v in state.settings().items() if k != "seed"}
    engine.default_params = {**(engine.default_params or {}), **settings}
    return settings
