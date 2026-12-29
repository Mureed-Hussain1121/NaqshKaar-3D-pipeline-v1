"""Command line:  naqshkaar-dashboard <command>   (or python -m naqshkaar_dashboard.cli <command>)

seed                          add the known engines (never overwrites one you edited)
create-key NAME --scope S     make an API key (worker | admin); shown ONCE
list-keys / revoke-key ID     manage keys
db-check                      database, migration, scraper contract, queue, workers
serve [--host H] [--port P]   run the API and the web UI
check-models                  check models waiting now (the server does this by itself)
remake-light ID... | --all [--dry-run]  make the file for the app again, where an older tool made it (needs no GPU)
select FILE                   work on the products in this list (ids from `catalogue targets --ids`)
choose FILE [--report F] [--leave-out F]  the final list from the scraper's candidates (`catalogue targets --candidates`), by their pictures
contact-sheet FILE [IDS]      a PDF with each product's picture, cut-out, name and size, to look at before GPU time
run [--no-queue]              do every step that needs no person: pictures, cut-outs, checks, jobs; safe to repeat
flow [--all] [--json]         where every product is, what stops it and who does what next
calibration [--queue]         eight varied products to test the GPU worker with
gpu-test STEP [--keep]        the first day on the GPU: memory, a, b, c, d, e; makes one comparison sheet a step
gpu-test several              one photo against several, both ways, on one sheet (needs the GPU computer)
replace-list [--output FILE]  rows entered by hand in Supabase next to what would replace them (reads only)
get-cutout-model [--from F]   download the background remover (224 MB, MIT) and check it
get-click-model               download the model behind "Click the object" (155 MB, Apache 2.0) and check it; optional
supabase-check [--key K]      is Supabase reachable and does its table match? (reads only)
publish ID... | --all-ready [--dry-run] [--overwrite-manual]
publish-refresh               update price / stock / still-sold of published products
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from naqshkaar_dashboard import scraper, seeds
from naqshkaar_dashboard.db import get_engine, session_scope
from naqshkaar_dashboard.models import (
    ACTIVE_JOB_STATUSES,
    KEY_SCOPES,
    ApiKey,
    GenerationEngine,
    GenerationJob,
)
from naqshkaar_dashboard.security import display_prefix, generate_key, hash_key
from naqshkaar_dashboard.services import assets, flow, jobs, publish
from naqshkaar_dashboard.storage import get_storage
from naqshkaar_dashboard.supabase import Supabase, SupabaseError


def seed() -> int:
    with session_scope() as s:
        added, updated = [], []
        for spec in seeds.ENGINES:
            row = s.get(GenerationEngine, spec["code"])
            if row and any(all(getattr(row, k) == v for k, v in was.items()) for was in seeds.FORMER.get(row.code, [])):
                for k in seeds.FORMER[row.code][0]:
                    setattr(row, k, spec[k])
                updated.append(row.code)
                continue
            # RETURNING, not rowcount: with ON CONFLICT DO NOTHING the driver may report rowcount
            # as -1 ("unknown"), which is truthy and would claim every engine was added.
            inserted = s.execute(
                insert(GenerationEngine)
                .values(**spec)
                .on_conflict_do_nothing(index_elements=["code"])
                .returning(GenerationEngine.code)
            ).first()
            if inserted is not None:
                added.append(spec["code"])
    if updated:
        print(f"Engines brought up to date (they still had the former settings): {', '.join(updated)}")
    if added or not updated:
        print(f"Engines added: {', '.join(added)}" if added else "Engines: all present (none changed)")
    return 0


def create_key(name: str, scope: str) -> int:
    key = generate_key()
    with session_scope() as s:
        row = ApiKey(name=name, scope=scope, prefix=display_prefix(key), key_hash=hash_key(key))
        s.add(row)
        s.flush()
        key_id = row.id
    print(
        f"Created {scope} key #{key_id} '{name}'. Copy it now; it is not shown again:\n\n  {key}\n"
    )
    if scope == "worker":
        print(
            "On the GPU machine set:  STUDIO_API_KEY=<the key>  and  STUDIO_URL=http://<this machine>:8100"
        )
    return 0


def list_keys() -> int:
    with session_scope() as s:
        rows = s.scalars(select(ApiKey).order_by(ApiKey.id)).all()
        for k in rows:
            state = f"revoked {k.revoked_at:%Y-%m-%d}" if k.revoked_at else "active"
            used = f"{k.last_used_at:%Y-%m-%d %H:%M}" if k.last_used_at else "never"
            print(
                f"#{k.id:<3} {k.scope:<6} {k.prefix}...  {state:<18} last used {used:<16} {k.name}"
            )
        if not rows:
            print("No keys. Create one with: naqshkaar-dashboard create-key <name> --scope worker")
    return 0


def revoke_key(key_id: int) -> int:
    with session_scope() as s:
        key = s.get(ApiKey, key_id)
        if key is None:
            print(f"No key #{key_id}", file=sys.stderr)
            return 2
        if key.revoked_at is None:
            key.revoked_at = jobs.now_utc()
        print(f"Key #{key_id} '{key.name}' revoked; anything using it is refused from now on.")
    return 0


def db_check() -> int:
    try:
        with get_engine().connect() as conn:
            version = conn.execute(text("SHOW server_version")).scalar_one()
            revision = (
                conn.execute(text("SELECT version_num FROM studio.alembic_version")).scalar()
                if conn.execute(text("SELECT to_regclass('studio.alembic_version')")).scalar()
                else None
            )
            problems = scraper.verify_contract(conn)
    except SQLAlchemyError as exc:
        print(
            f"Cannot connect: {str(exc).splitlines()[0]}\nIs the scraper's PostgreSQL running, and is "
            "DATABASE_URL in backend/.env right?",
            file=sys.stderr,
        )
        return 1
    print(f"PostgreSQL {version}: connected")
    print(f"Studio migration: {revision or 'none (run: alembic upgrade head)'}")
    print("Scraper tables: " + ("OK" if not problems else "PROBLEMS"))
    for p in problems:
        print(f"  - {p}")
    if revision and not problems:
        with session_scope() as s:
            products = s.scalar(
                select(func.count())
                .select_from(scraper.catalogue)
                .where(scraper.catalogue.c.is_active.is_(True))
            )
            engines = s.scalars(
                select(GenerationEngine.code).where(GenerationEngine.is_enabled)
            ).all()
            by_status = dict(
                s.execute(
                    select(GenerationJob.status, func.count()).group_by(GenerationJob.status)
                ).all()
            )
            online = jobs.online_workers(s)
            keys = s.scalar(
                select(func.count()).select_from(ApiKey).where(ApiKey.revoked_at.is_(None))
            )
        print(f"Active products: {products}")
        print(f"Engines: {', '.join(engines) or 'none (run: naqshkaar-dashboard seed)'}")
        print(
            "Jobs: " + (", ".join(f"{k}={v}" for k, v in sorted(by_status.items())) or "none yet")
        )
        print(
            f"Workers online: {len(online)}"
            + "".join(f"\n  - {w.id} ({', '.join(w.engines)})" for w in online)
        )
        print(f"Active API keys: {keys}")
    return 0 if revision and not problems else 1


def check_models() -> int:
    n = assets.check_pending(get_engine(), get_storage(), limit=1000)
    print(f"Checked {n} model(s).")
    return 0


def remake_light(ids: list[str], every: bool, dry_run: bool) -> int:
    """The files for the app, again. IDS: a model (its first letters are enough) or a product's number."""
    from naqshkaar_dashboard.models import Asset

    if not ids and not every:
        print("Say which models, or --all for every one that is out of date.", file=sys.stderr)
        return 2
    with session_scope() as db:
        titles = dict(db.execute(select(scraper.catalogue.c.id, scraper.catalogue.c.title)).tuples().all())
        rows = db.scalars(select(Asset).order_by(Asset.created_at)).all()
        if every:
            chosen = [a for a in rows if assets.wants_new_light(a)]
        else:
            chosen = [a for a in rows if any(str(a.id).startswith(i) or str(a.product_id) == i for i in ids)
                      and a.fit_path and a.status not in ("received", "checking")]  # fmt: skip
        todo = [(a.id, f"{str(a.id)[:8]}  {titles.get(a.product_id, '?')} ({a.status})") for a in chosen]
    if not todo:
        print("Nothing to do: every model has a current file for the app." if every else "No model matches.")
        return 0 if every else 2
    if dry_run:
        print(f"{len(todo)} file(s) would be made again, about {len(todo) * 16 // 60 + 1} minute(s):")
        print("\n".join(f"  {name}" for _, name in todo))
        return 0
    failed = 0
    for n, (asset_id, name) in enumerate(todo, 1):
        try:
            with session_scope() as db:
                asset = db.get(Asset, asset_id)
                good = assets.remake_light(db, get_storage(), asset)
                why = "" if good else next((c["message"] for c in asset.checks if c["outcome"] == "fail"
                                            and c["code"] in assets.LIGHT_CODES), "unknown")  # fmt: skip
        except (jobs.JobError, OSError, ValueError) as exc:
            good, why = False, str(exc)
        failed += not good
        print(f"[{n}/{len(todo)}] {name}: " + ("made" if good else f"NOT made. {why}"), flush=True)
    print(f"{len(todo) - failed} made, {failed} not. Products that are live now say “newer version here” on the Publish page.")
    return 1 if failed else 0


NAQSHKAAR_COLUMNS = (
    "id", "name", "category", "type", "description", "brand", "retailer", "product_url", "price",
    "currency", "price_checked_at", "width", "depth", "height", "dimension_unit", "color", "material",
    "model_path", "thumbnail_path", "model_format", "is_active", "created_at", "updated_at",
)
# contract v1; added by docs/supabase/002_catalogue_contract_v1.sql
EXTRA_COLUMNS = ("source_product_id", "line_id", "variant_label", "in_stock", "dimension_source",
                 "dimension_confidence", "components")  # fmt: skip


def supabase_check(key: str | None) -> int:
    """Read-only: reach Supabase and compare its products table with what the publisher writes."""
    import httpx

    from naqshkaar_dashboard.config import get_settings

    s = get_settings()
    if not s.supabase_url:
        print("SUPABASE_URL is not set in backend/.env", file=sys.stderr)
        return 2
    client = Supabase(s.supabase_url, key or s.supabase_service_key, s.supabase_bucket, s.supabase_table)
    if not client.key:
        print("No key: set SUPABASE_SERVICE_KEY in backend/.env, or pass --key <publishable key>", file=sys.stderr)
        return 2
    try:
        row = client.sample_row()
    except SupabaseError as exc:
        print(f"Supabase: {exc}", file=sys.stderr)
        return 1
    print(f"Supabase {s.supabase_url}: reachable, table '{s.supabase_table}' readable")
    if row is None:
        print("The table is empty (or Row Level Security hides every row from this key).")
        return 0
    missing = [c for c in NAQSHKAAR_COLUMNS if c not in row]
    print("Columns Naqshkaar reads: " + ("all present" if not missing else f"MISSING {', '.join(missing)}"))
    extra = [c for c in EXTRA_COLUMNS if c in row]
    later = [c for c in EXTRA_COLUMNS if c not in row]
    print(f"Contract v1 columns: {', '.join(extra) or 'none yet'}"
          + (f"; not added yet: {', '.join(later)} (docs/supabase/002_catalogue_contract_v1.sql)" if later else ""))  # fmt: skip
    if row.get("thumbnail_path"):
        url = client.public_url(row["thumbnail_path"])
        code = httpx.get(url, timeout=30).status_code
        print(f"Bucket '{s.supabase_bucket}' public read: {'OK' if code == 200 else f'HTTP {code}'}")
    print("Service key: " + ("set" if s.supabase_service_key else "NOT SET (needed to publish)"))
    client.close()
    return 0 if not missing else 1


def publish_cmd(ids: list[int], all_ready: bool, dry_run: bool, overwrite_manual: bool,
                replaces: str | None = None) -> int:  # fmt: skip
    from naqshkaar_dashboard.deps import image_client

    if replaces and (all_ready or len(ids) != 1):
        print("--replaces names one row: give exactly one product id", file=sys.stderr)
        return 2
    storage = get_storage()
    with session_scope() as db:
        if all_ready:
            ids = [i["product_id"] for i in publish.overview(db, storage) if i["state"] in ("ready", "update_ready")]
    if not ids:
        print("Nothing to publish (no approved product is ready). See the Publish page.")
        return 0
    images = image_client()
    client = next(images)
    supa = Supabase.from_settings()
    failed = 0
    try:
        for product_id in ids:
            with session_scope() as db:
                r = publish.publish_product(db, storage, supa, client, product_id, by="command line",
                                            dry_run=dry_run, overwrite_manual=overwrite_manual, replaces=replaces)  # fmt: skip
            print(f"#{product_id:<5} {r.status:<10} {r.message}")
            if dry_run and r.row:
                for k, v in r.row.items():
                    print(f"         {k:<17} {str(v)[:90]}")
            failed += r.status == "failed"
    finally:
        supa.close()
        images.close()
    return 1 if failed else 0


def get_cutout_model(source: str | None) -> int:
    import hashlib
    import shutil
    from pathlib import Path

    import httpx

    from naqshkaar_dashboard import cutout
    from naqshkaar_dashboard.config import get_settings

    target = get_settings().cutout_model
    if target.is_file():
        print(f"Already there: {target}")
        return 0
    if source:
        with open(source, "rb") as fh:
            if hashlib.file_digest(fh, "sha256").hexdigest() != cutout.MODEL_SHA256:
                print("That file is not the expected model (its checksum differs)", file=sys.stderr)
                return 1
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(source), target)
    else:
        with httpx.Client(timeout=120) as client:
            cutout.download_model(target, client)
    print(f"Saved and checked: {target}")
    return 0


def get_click_model() -> int:
    import httpx

    from naqshkaar_dashboard import segment

    try:
        with httpx.Client(timeout=120, headers={"User-Agent": "Naqshkaar-Dashboard"}) as client:
            segment.download(client, lambda line: print(line, flush=True))
    except (httpx.HTTPError, RuntimeError) as exc:
        print(f"Not fetched: {exc}", file=sys.stderr)
        return 1
    print(f"{segment.NAME} is ready.")
    return 0


def select_cmd(file: str) -> int:
    import re
    from pathlib import Path

    ids = [int(n) for n in re.findall(r"^\s*(\d+)", Path(file).read_text(encoding="utf-8"), re.M)]
    if not ids:
        print("No product ids in that file (one per line)", file=sys.stderr)
        return 2
    try:
        with session_scope() as db:
            count = flow.select_products(db, ids)
    except jobs.JobError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Working on {count} product(s) now.")
    return 0


def choose_cmd(file: str, report: str | None, fetch: bool, left_out: str | None) -> int:
    import json
    from pathlib import Path

    from naqshkaar_dashboard.config import get_settings
    from naqshkaar_dashboard.cutout import BiRefNet, CutoutModelMissing
    from naqshkaar_dashboard.deps import image_client
    from naqshkaar_dashboard.services import choose, pictures

    s = get_settings()
    say = lambda line: print(line, flush=True)  # noqa: E731
    problems: list[str] = []
    try:
        offer = choose.read_offer(json.loads(Path(file).read_text(encoding="utf-8")))
        seen = choose.read_left_out(Path(left_out).read_text(encoding="utf-8")) if left_out else {}
        if fetch:
            clients = image_client()
            try:
                shop = pictures.PictureShop(next(clients), s.picture_gap_seconds)
                problems = choose.prepare(get_engine(), get_storage(), shop, [i for g in offer for i in g["ids"]], say)
            finally:
                clients.close()
        ids, text_ = choose.choose(get_engine(), get_storage(), BiRefNet(s.cutout_model), offer, say, seen)
        if not ids:
            print("No candidate has a picture that can be used.", file=sys.stderr)
            return 1
        with session_scope() as db:
            flow.select_products(db, ids)
    except (ValueError, CutoutModelMissing, RuntimeError, jobs.JobError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(text_)
    if report:
        Path(report).write_text(text_, encoding="utf-8")
        print(f"Saved to {report}")
    print(f"Working on {len(ids)} product(s) now. Nothing is queued.")
    for problem in problems:
        print(f"  problem: {problem}")
    return 1 if problems else 0


def contact_sheet(file: str, ids: list[int]) -> int:
    from pathlib import Path

    from naqshkaar_dashboard.services import sheet

    try:
        with session_scope() as db:
            count = sheet.write(db, get_storage(), ids or flow.selected(db), Path(file))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{count} page(s): {Path(file).resolve()}")
    return 0


def run_cmd(ids: list[int], engine_code: str | None, queue: bool) -> int:
    from naqshkaar_dashboard.config import get_settings
    from naqshkaar_dashboard.cutout import BiRefNet
    from naqshkaar_dashboard.deps import image_client
    from naqshkaar_dashboard.services import pictures

    s = get_settings()
    with session_scope() as db:
        ids = ids or flow.selected(db)
    if not ids:
        print("No products are selected. In the scraper run `catalogue targets --ids targets.txt`, then here\n"
              "`naqshkaar-dashboard select targets.txt`. Or name product ids after `run`.")  # fmt: skip
        return 2
    clients = image_client()
    try:
        shop = pictures.PictureShop(next(clients), s.picture_gap_seconds)
        done = flow.run(get_engine(), get_storage(), shop, BiRefNet(s.cutout_model), ids,
                        engine_code=engine_code or s.default_engine, queue=queue, say=lambda line: print(line, flush=True))  # fmt: skip
    finally:
        clients.close()
    print(f"Pictures fetched {done.pictures}, cut-outs made {done.cutouts}, jobs queued {done.queued}, built here "
          f"{done.built}, models checked {done.checked}, sizes changed {done.stale}.")  # fmt: skip
    for problem in done.problems or []:
        print(f"  problem: {problem}")
    print()
    flow_cmd(False, False, set(ids))
    return 1 if done.problems else 0


def flow_cmd(all_products: bool, as_json: bool, only: set[int] | None = None) -> int:
    with session_scope() as db:
        report = flow.overview(db, all_products=all_products or only is not None, only=only)
    if as_json:
        import json

        print(json.dumps(report, indent=1, ensure_ascii=False))
        return 0
    print(" | ".join(f"{s['code'].replace('_', ' ')} {s['here']}" for s in report["stages"]))
    for item in report["items"]:
        print(f"#{item['product_id']:<5} {item['stage'].replace('_', ' '):<10} {item['title'][:46]:<47}"
              f"{item['who']}: {item['action']}")  # fmt: skip
        if item["blocker"]:
            print(f"{'':18}{item['blocker']}")
    return 0


def calibration_cmd(queue: bool, engine_code: str | None) -> int:
    from naqshkaar_dashboard.config import get_settings
    from naqshkaar_dashboard.services import pictures

    missing = 0
    with session_scope() as db:
        active = set(db.scalars(select(GenerationJob.product_id).where(GenerationJob.status.in_(ACTIVE_JOB_STATUSES))))
        found = flow.calibration(db)
    for kind, product_id, title in found:
        note = ""
        if product_id is None:
            missing += 1
        elif queue and product_id in active:
            note = "  (already in the queue)"
        elif queue:
            try:  # each in its own session: one that cannot be queued does not take the others back
                with session_scope() as db:
                    jobs.create_picture_job(db, get_storage(), picture=pictures.chosen(db, product_id),
                                            engine_code=engine_code or get_settings().default_engine, priority=50,
                                            note=f"Calibration: {kind}")  # fmt: skip
                note = "  queued"
            except (jobs.JobError, ValueError) as exc:
                missing += 1
                note = f"  NOT queued: {exc}"
        print(f"{kind:<22} {'#' + str(product_id) if product_id else '-':<7} {title}{note}")
    return 1 if missing else 0


def gpu_test_cmd(step: str | None, keep: bool, use: bool, output: str | None, engine_code: str, sleep=None) -> int:
    import time
    from pathlib import Path

    from naqshkaar_dashboard.config import get_settings
    from naqshkaar_dashboard.services import gpu_test

    storage, state = get_storage(), gpu_test.State(get_settings().data_dir)
    say = lambda line: print(line, flush=True)  # noqa: E731
    try:
        if use:
            with session_scope() as db:
                settings = gpu_test.use(db, state, engine_code)
            say(f"{engine_code} uses these settings from now on: {settings}")
            return 0
        if step is None:
            say(f"Kept: {', '.join(state.kept) or 'nothing yet'}")
            for code, (what, _) in gpu_test.STEPS.items():
                with session_scope() as db:
                    made = sum(r.asset is not None for r in gpu_test.results(db, state, code))
                say(f"  {code}  {what:<32}{made} of {len(state.products) or 8} made")
            return 0
        name = "a" if step == "memory" else step
        if keep and step != "memory":
            with session_scope() as db:
                found = gpu_test.results(db, state, name)
                if not any(r.asset for r in found):
                    raise jobs.JobError(f"Step {name} has no models yet: run it first")
                before = state.before(name)
                judged = gpu_test.verdicts(found, gpu_test.results(db, state, before) if before else None)
            state.kept = sorted({*state.kept, name})
            state.save()
            say(f"Step {name} is kept: {gpu_test.STEPS[name][0]}.")
            if before and not gpu_test.better_on_most(judged):
                say(f"Careful: the score was better on only {judged.count('better')} of {len(judged)}. Yours is the last word.")
            return 0
        if name > "a" and "a" not in state.kept:
            raise jobs.JobError("Step a comes first; then `naqshkaar-dashboard gpu-test a --keep`")
        with session_scope() as db:
            queued = gpu_test.start(db, storage, state, name, engine_code=engine_code, only_first=step == "memory", say=say)
        state.save()
        say(f"{queued} job(s) queued. The dashboard and the worker have to be running; Ctrl+C stops only this waiting.")
        gpu_test.wait(get_engine(), state, name, say=say, sleep=sleep or time.sleep)
    except jobs.JobError as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        say("Stopped waiting. The jobs go on; the same command picks them up again.")
        return 1
    with session_scope() as db:
        now = gpu_test.results(db, state, name)
        if step == "memory":
            for line in gpu_test.memory_report(now[0]):
                say(line)
            return 0 if now[0].asset else 1
        before = state.before(name)
        old = gpu_test.results(db, state, before) if before else None
        judged = gpu_test.verdicts(now, old)
        page = gpu_test.sheet(storage, state, name, now, old)
    path = Path(output) if output else get_settings().data_dir / "gpu-test" / f"step-{name}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    page.save(path, quality=92)
    for r, verdict in zip(now, judged, strict=True):
        like = "-" if r.overlap is None else f"{r.overlap:.0%}"
        say(f"{r.kind:<22} like the photo {like:>4}  {verdict or ''}{'  ' + r.trouble if r.trouble else ''}")
    if before:
        say(f"Against step {before}: better on {judged.count('better')} of {len(judged)}, worse on {judged.count('worse')}. "
            + ("Look at the sheet too." if gpu_test.better_on_most(judged) else "Not better on most: do not keep it."))  # fmt: skip
    say(f"Sheet: {path.resolve()}\nTo keep it: naqshkaar-dashboard gpu-test {name} --keep")
    return 0


def gpu_several_cmd(output: str | None, engine_code: str, sleep=None) -> int:
    """One photo, `cycle` and `route`, with the same settings and seed, on one sheet."""
    import time
    from pathlib import Path

    from naqshkaar_dashboard.config import get_settings
    from naqshkaar_dashboard.services import gpu_test

    storage, state = get_storage(), gpu_test.State(get_settings().data_dir)
    say = lambda line: print(line, flush=True)  # noqa: E731
    try:
        with session_scope() as db:
            products = gpu_test.start_several(db, storage, state, engine_code=engine_code, say=say)
        say(f"{len(products)} product(s), three models each. The dashboard and the worker have to be running; Ctrl+C stops only this waiting.")
        these = gpu_test.several_state(state, products)
        for step in gpu_test.WAYS:
            gpu_test.wait(get_engine(), these, step, say=say, sleep=sleep or time.sleep)
    except jobs.JobError as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        say("Stopped waiting. The jobs go on; the same command picks them up again.")
        return 1
    with session_scope() as db:
        found = {step: gpu_test.results(db, these, step) for step in gpu_test.WAYS}
        page = gpu_test.several_sheet(storage, found)
    path = Path(output) if output else get_settings().data_dir / "gpu-test" / "several.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    page.save(path, quality=92)
    for step, results in found.items():
        like = [r.overlap for r in results if r.overlap is not None]
        say(f"{gpu_test.WAYS[step][0]:<20} like the photo {sum(like) / len(like):.0%}" if like else f"{gpu_test.WAYS[step][0]:<20} no model")
    say(f"Sheet: {path.resolve()}\nLook at the backs and sides too (Review). To change how several photos are used: Settings, Quality.")
    return 0


def replace_list(output: str | None) -> int:
    from pathlib import Path

    from naqshkaar_dashboard.services import replace

    supa = Supabase.from_settings()
    if not supa.configured:
        print("Supabase is not configured (SUPABASE_URL / SUPABASE_SERVICE_KEY)", file=sys.stderr)
        return 2
    try:
        with session_scope() as db:
            text_ = replace.render(replace.plan(db, get_storage(), supa))
    except SupabaseError as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        supa.close()
    if output:
        Path(output).write_text(text_, encoding="utf-8")
        print(f"Saved to {output}")
    else:
        print(text_)
    return 0


def publish_refresh() -> int:
    supa = Supabase.from_settings()
    if not supa.configured:
        print("Supabase is not configured (SUPABASE_URL / SUPABASE_SERVICE_KEY)", file=sys.stderr)
        return 2
    with session_scope() as db:
        counts = publish.refresh_published(db, supa)
    supa.close()
    print(f"Updated {counts['updated']} product(s) in Supabase; {counts['failed']} failed.")
    return 1 if counts["failed"] else 0


def serve(host: str, port: int) -> int:
    import uvicorn

    uvicorn.run("naqshkaar_dashboard.main:app", host=host, port=port)
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="naqshkaar-dashboard",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed")
    p = sub.add_parser("create-key")
    p.add_argument("name")
    p.add_argument("--scope", choices=KEY_SCOPES, required=True)
    sub.add_parser("list-keys")
    p = sub.add_parser("revoke-key")
    p.add_argument("key_id", type=int)
    sub.add_parser("db-check")
    p = sub.add_parser("serve")
    p.add_argument(
        "--host", default="127.0.0.1", help="0.0.0.0 lets a GPU worker on another machine connect"
    )
    p.add_argument("--port", type=int, default=8100)
    sub.add_parser("check-models")
    p = sub.add_parser("remake-light")
    p.add_argument("ids", nargs="*", help="models (the first letters are enough) or product numbers")
    p.add_argument("--all", action="store_true", dest="every", help="every model whose file is missing or out of date")
    p.add_argument("--dry-run", action="store_true", help="only say which")
    p = sub.add_parser("select")
    p.add_argument("file")
    p = sub.add_parser("choose")
    p.add_argument("file", help="written by `catalogue targets --candidates`")
    p.add_argument("--report", help="also save the list, what is held and why (Markdown)")
    p.add_argument("--leave-out", metavar="FILE", help="products whose pictures you saw will not do: `id reason` a line")
    p.add_argument("--no-fetch", action="store_true", help="use only the pictures that are here already")
    p = sub.add_parser("contact-sheet")
    p.add_argument("file", help="the PDF to write")
    p.add_argument("ids", nargs="*", type=int, help="product ids (default: the selected products)")
    p = sub.add_parser("run")
    p.add_argument("ids", nargs="*", type=int, help="product ids (default: the selected products)")
    p.add_argument("--engine")
    p.add_argument("--no-queue", action="store_true", help="prepare pictures only")
    p = sub.add_parser("flow")
    p.add_argument("--all", action="store_true", dest="all_products")
    p.add_argument("--json", action="store_true", dest="as_json")
    p = sub.add_parser("calibration")
    p.add_argument("--queue", action="store_true")
    p.add_argument("--engine")
    p = sub.add_parser("gpu-test")
    p.add_argument("step", nargs="?", choices=("memory", "a", "b", "c", "d", "e", "several"), help="none: show where the test stands")
    p.add_argument("--keep", action="store_true", help="this step's change stays for the steps after it")
    p.add_argument("--use", action="store_true", help="make everything kept the engine's settings for all jobs")
    p.add_argument("--output", help="the sheet to write (default: DATA_DIR/gpu-test/step-STEP.jpg)")
    p.add_argument("--engine", default="trellis2")
    p = sub.add_parser("replace-list")
    p.add_argument("--output")
    p = sub.add_parser("get-cutout-model")
    p.add_argument("--from", dest="source", help="a copy you already have")
    sub.add_parser("get-click-model")
    p = sub.add_parser("supabase-check")
    p.add_argument("--key", help="a key to test with (e.g. the publishable key, read-only)")
    p = sub.add_parser("publish")
    p.add_argument("ids", nargs="*", type=int, help="product ids")
    p.add_argument("--all-ready", action="store_true", help="every approved product that is ready")
    p.add_argument("--dry-run", action="store_true", help="show what would be written; write nothing")
    p.add_argument("--overwrite-manual", action="store_true",
                   help="also overwrite a Supabase row this dashboard did not create")
    p.add_argument("--replaces", metavar="ROW", help="the Supabase row this product takes over (from replace-list)")
    sub.add_parser("publish-refresh")
    args = parser.parse_args(argv)
    handlers = {
        "seed": lambda: seed(),
        "create-key": lambda: create_key(args.name, args.scope),
        "list-keys": lambda: list_keys(),
        "revoke-key": lambda: revoke_key(args.key_id),
        "db-check": lambda: db_check(),
        "serve": lambda: serve(args.host, args.port),
        "check-models": lambda: check_models(),
        "remake-light": lambda: remake_light(args.ids, args.every, args.dry_run),
        "select": lambda: select_cmd(args.file),
        "choose": lambda: choose_cmd(args.file, args.report, not args.no_fetch, args.leave_out),
        "contact-sheet": lambda: contact_sheet(args.file, args.ids),
        "run": lambda: run_cmd(args.ids, args.engine, not args.no_queue),
        "flow": lambda: flow_cmd(args.all_products, args.as_json),
        "calibration": lambda: calibration_cmd(args.queue, args.engine),
        "gpu-test": lambda: gpu_several_cmd(args.output, args.engine) if args.step == "several" else gpu_test_cmd(args.step, args.keep, args.use, args.output, args.engine),
        "replace-list": lambda: replace_list(args.output),
        "get-cutout-model": lambda: get_cutout_model(args.source),
        "get-click-model": lambda: get_click_model(),
        "supabase-check": lambda: supabase_check(args.key),
        "publish": lambda: publish_cmd(args.ids, args.all_ready, args.dry_run, args.overwrite_manual, args.replaces),
        "publish-refresh": lambda: publish_refresh(),
    }
    sys.exit(handlers[args.command]())


if __name__ == "__main__":
    main()
