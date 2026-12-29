"""The contract with the catalogue scraper: what the dashboard reads from its tables.

The scraper owns schema `public` (stores, categories, products, product_images). The dashboard only
READS these tables, with two exceptions the scraper knows about (its docs/data_dictionary.md):
  * the 3D side writes `products.model3d_url`, `products.model_status` and `products.needs_model_refresh`;
  * products a person adds here are rows of one extra store, `own`. The scraper never reads, changes or switches off
    rows of that store.

What a person changes about a store's product never touches the store's row: it is kept in `studio.product_edits`. Read
products through `catalogue`, the view that lays the changes over the store's data; `products` is only for writing.

Every column the dashboard depends on is declared here, and nowhere else. `verify_contract()` checks
the real database still has them, so a scraper change that would break the dashboard shows up as one
clear message at start-up rather than as a confusing SQL error in the middle of a request.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Connection,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

scraper_meta = MetaData(schema="public")

stores = Table(
    "stores",
    scraper_meta,
    Column("id", Integer, primary_key=True),
    Column("slug", Text),
    Column("name", Text),
    Column("base_url", Text),
)

OWN_STORE = "own"  # products added by hand: see the top of this file

categories = Table(
    "categories",
    scraper_meta,
    Column("id", Integer, primary_key=True),
    Column("name", Text),
    Column("slug", Text),
    Column("parent_id", Integer),
    Column("placement_type", Text),
)

products = Table(
    "products",
    scraper_meta,
    Column("id", BigInteger, primary_key=True),
    Column("store_id", Integer),
    Column("source_product_id", Text),
    Column("source_url", Text),
    Column("line_id", Text),  # groups the colours and sizes of one product (scraper migration 0005)
    Column("variant_label", Text),
    Column("components", JSONB),  # the parts of a set
    Column("title", Text),
    Column("description", Text),
    Column("brand", Text),
    Column("category_id", Integer),
    Column("category_source", Text),  # scraped | manual (scraper migration 0004)
    Column("style", Text),
    Column("color", Text),
    Column("material", Text),
    Column("price", Numeric(12, 2)),
    Column("currency", Text),
    Column("in_stock", Boolean),
    Column("width_cm", Numeric(7, 1)),
    Column("depth_cm", Numeric(7, 1)),
    Column("height_cm", Numeric(7, 1)),
    Column("dimension_source", Text),
    Column("dimension_confidence", Text),
    Column("placement_type", Text),
    Column("needs_review", Boolean),
    Column("review_reasons", ARRAY(Text)),
    Column("product_url", Text),
    Column("attributes", JSONB),
    Column("is_active", Boolean),
    Column("model3d_url", Text),  # written by the dashboard (Phase 4)
    Column("model_status", Text),  # written by the dashboard (Phase 4)
    Column("needs_model_refresh", Boolean),  # set by the scraper, cleared by the dashboard
    Column("first_seen_at", DateTime(timezone=True)),
    Column("last_scraped_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
)

product_images = Table(
    "product_images",
    scraper_meta,
    Column("id", BigInteger, primary_key=True),
    Column("product_id", BigInteger),
    Column("source_url", Text),
    Column("position", Integer),
    Column("is_primary", Boolean),
    Column("width_px", Integer),  # as the store states it; may be empty
    Column("height_px", Integer),
    Column("ai_mark", Text),  # named | probable (scraper migration 0007)
)

scrape_runs = Table(
    "scrape_runs",
    scraper_meta,
    Column("id", Integer, primary_key=True),
    Column("store_id", Integer),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", Text),  # running | success | suspect | failed | stopped
    Column("urls_found", Integer),
    Column("products_new", Integer),
    Column("products_updated", Integer),
    Column("products_unchanged", Integer),
    Column("products_failed", Integer),
    Column("products_flagged", Integer),
    Column("notes", Text),
)

_WRITTEN_ONLY = {"source_url"}  # needed to add a product, not part of the view

# studio.products (migration 0010): every product as the dashboard sees it, with a person's changes laid over the
# store's data. Everything that reads products reads this.
catalogue = Table(
    "products",
    MetaData(schema="studio"),
    *(Column(c.name, c.type, primary_key=c.primary_key) for c in products.columns if c.name not in _WRITTEN_ONLY),
    Column("retailer", Text),  # the store's name; for a product added by hand the one a person gave
    Column("store_slug", Text),
    Column("price_checked_at", DateTime(timezone=True)),
    Column("edited", Boolean),
    Column("edit_version", Integer),
    Column("deleted_at", DateTime(timezone=True)),
)

CONTRACT_TABLES = (stores, categories, products, product_images, scrape_runs)


def verify_contract(conn: Connection) -> list[str]:
    """Problems with the scraper's tables, as readable lines. An empty list means all is well."""
    rows = conn.execute(
        text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public'"
        )
    ).all()
    present: dict[str, set[str]] = {}
    for table, column in rows:
        present.setdefault(table, set()).add(column)
    problems: list[str] = []
    for table in CONTRACT_TABLES:
        if table.name not in present:
            problems.append(
                f"public.{table.name} is missing: run the scraper's migrations first "
                "(catalogue-scraper: alembic upgrade head)"
            )
            continue
        missing = [c.name for c in table.columns if c.name not in present[table.name]]
        if missing:
            problems.append(
                f"public.{table.name} has no column(s) {', '.join(missing)}: the scraper's schema "
                "changed; update naqshkaar_dashboard/scraper.py"
            )
    return problems
