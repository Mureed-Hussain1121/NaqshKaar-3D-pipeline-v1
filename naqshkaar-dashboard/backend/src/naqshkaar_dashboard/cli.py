"""Command line:  naqshkaar-dashboard <command>   (or python -m naqshkaar_dashboard.cli <command>)

seed                          add the known engines (never overwrites one you edited)
create-key NAME --scope S     make an API key (worker | admin); shown ONCE
list-keys / revoke-key ID     manage keys
db-check                      database, migration, scraper contract, queue, workers
serve [--host H] [--port P]   run the API and the web UI
check-models                  check models waiting now (the server does this by itself)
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
from naqshkaar_dashboard.models import KEY_SCOPES, ApiKey, GenerationEngine, GenerationJob
from naqshkaar_dashboard.security import display_prefix, generate_key, hash_key
from naqshkaar_dashboard.services import assets, jobs, publish
from naqshkaar_dashboard.storage import get_storage
from naqshkaar_dashboard.supabase import Supabase, SupabaseError


def seed() -> int:
    with session_scope() as s:
        added = []
        for spec in seeds.ENGINES:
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
                .select_from(scraper.products)
                .where(scraper.products.c.is_active.is_(True))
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


NAQSHKAAR_COLUMNS = (
    "id", "name", "category", "type", "description", "brand", "retailer", "product_url", "price",
    "currency", "price_checked_at", "width", "depth", "height", "dimension_unit", "color", "material",
    "model_path", "thumbnail_path", "model_format", "is_active", "created_at", "updated_at",
)
EXTRA_COLUMNS = ("source_product_id", "dimension_source", "dimension_confidence")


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
    print(f"Extra columns (docs/supabase/001_publish_support.sql): {', '.join(extra) or 'not added yet'}")
    if s.supabase_extra_columns and len(extra) < len(EXTRA_COLUMNS):
        print("SUPABASE_EXTRA_COLUMNS=true but the columns are missing: run the SQL first.", file=sys.stderr)
        missing.append("extra")
    if row.get("thumbnail_path"):
        url = client.public_url(row["thumbnail_path"])
        code = httpx.get(url, timeout=30).status_code
        print(f"Bucket '{s.supabase_bucket}' public read: {'OK' if code == 200 else f'HTTP {code}'}")
    print("Service key: " + ("set" if s.supabase_service_key else "NOT SET (needed to publish)"))
    client.close()
    return 0 if not missing else 1


def publish_cmd(ids: list[int], all_ready: bool, dry_run: bool, overwrite_manual: bool) -> int:
    from naqshkaar_dashboard.deps import image_client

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
                                            dry_run=dry_run, overwrite_manual=overwrite_manual)  # fmt: skip
            print(f"#{product_id:<5} {r.status:<10} {r.message}")
            if dry_run and r.row:
                for k, v in r.row.items():
                    print(f"         {k:<17} {str(v)[:90]}")
            failed += r.status == "failed"
    finally:
        supa.close()
        images.close()
    return 1 if failed else 0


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
    p = sub.add_parser("supabase-check")
    p.add_argument("--key", help="a key to test with (e.g. the publishable key, read-only)")
    p = sub.add_parser("publish")
    p.add_argument("ids", nargs="*", type=int, help="product ids")
    p.add_argument("--all-ready", action="store_true", help="every approved product that is ready")
    p.add_argument("--dry-run", action="store_true", help="show what would be written; write nothing")
    p.add_argument("--overwrite-manual", action="store_true",
                   help="also overwrite a Supabase row this dashboard did not create")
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
        "supabase-check": lambda: supabase_check(args.key),
        "publish": lambda: publish_cmd(args.ids, args.all_ready, args.dry_run, args.overwrite_manual),
        "publish-refresh": lambda: publish_refresh(),
    }
    sys.exit(handlers[args.command]())


if __name__ == "__main__":
    main()
