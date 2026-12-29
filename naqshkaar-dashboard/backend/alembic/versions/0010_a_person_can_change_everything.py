"""A person's changes beside the store's data, added products, history, the bin and settings.

  * studio.product_edits and the view studio.products, which lays the changes over public.products;
  * studio.activity: who did what, when, before and after;
  * deleted_at / deleted_by on jobs, pictures and models: the bin;
  * studio.settings;
  * uploads (product_pictures.origin, assets.uploaded_by) and what was done to a published row.

The view names the scraper's columns one by one. The scraper may add columns freely; before it renames, retypes or drops
one that is listed here, this view has to be dropped (alembic downgrade 0009) and made again.

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

BIN = ("generation_jobs", "product_pictures", "assets")

VIEW = """
CREATE VIEW studio.products AS
SELECT p.id, p.store_id, p.source_product_id, p.line_id, p.variant_label,
       CASE WHEN e.components IS NULL THEN p.components
            WHEN jsonb_array_length(e.components) = 0 THEN NULL ELSE e.components END AS components,
       coalesce(e.title, p.title) AS title,
       nullif(coalesce(e.description, p.description), '') AS description,
       p.brand,
       coalesce(e.category_id, p.category_id) AS category_id,
       CASE WHEN e.category_id IS NULL THEN p.category_source ELSE 'manual' END AS category_source,
       p.style,
       nullif(coalesce(e.color, p.color), '') AS color,
       nullif(coalesce(e.material, p.material), '') AS material,
       coalesce(e.price, p.price) AS price,
       p.currency,
       coalesce(e.in_stock, p.in_stock) AS in_stock,
       coalesce(e.width_cm, p.width_cm) AS width_cm,
       coalesce(e.depth_cm, p.depth_cm) AS depth_cm,
       coalesce(e.height_cm, p.height_cm) AS height_cm,
       CASE WHEN e.width_cm IS NULL THEN p.dimension_source ELSE 'manual' END AS dimension_source,
       CASE WHEN e.width_cm IS NULL THEN p.dimension_confidence ELSE 'high' END AS dimension_confidence,
       CASE WHEN e.category_id IS NULL THEN p.placement_type ELSE c.placement_type END AS placement_type,
       (p.needs_review AND (e.product_id IS NULL OR cardinality(r.reasons) > 0)) AS needs_review,
       r.reasons AS review_reasons,
       coalesce(e.product_url, p.product_url) AS product_url,
       p.attributes, p.is_active, p.model3d_url, p.model_status, p.needs_model_refresh, p.first_seen_at,
       p.last_scraped_at,
       greatest(p.updated_at, e.updated_at) AS updated_at,
       coalesce(nullif(p.attributes->'own'->>'retailer', ''), s.name) AS retailer,
       s.slug AS store_slug,
       CASE WHEN e.price IS NULL THEN p.last_scraped_at ELSE e.price_checked_at END AS price_checked_at,
       (e.product_id IS NOT NULL AND e.about <> '{}'::jsonb) AS edited,
       coalesce(e.version, 0) AS edit_version,
       e.deleted_at
FROM public.products p
JOIN public.stores s ON s.id = p.store_id
LEFT JOIN studio.product_edits e ON e.product_id = p.id
LEFT JOIN public.categories c ON c.id = e.category_id
CROSS JOIN LATERAL (
    SELECT coalesce(array_agg(x.code ORDER BY x.n), '{}'::text[]) AS reasons
    FROM unnest(p.review_reasons) WITH ORDINALITY AS x(code, n)
    WHERE e.product_id IS NULL OR NOT (
        (e.width_cm IS NOT NULL AND (x.code LIKE 'dimension%' OR x.code LIKE 'multiple_dimension_sets%'))
        OR (e.category_id IS NOT NULL AND (x.code LIKE 'category_conflict%' OR x.code LIKE 'unmapped_category%'))
        OR (e.price IS NOT NULL AND x.code LIKE 'multiple_prices%')
        OR (e.components IS NOT NULL AND x.code LIKE 'set_parts_missing%')
        OR (e.description IS NOT NULL AND x.code LIKE 'missing_description%')
        OR x.code = ANY (e.accepted_reasons))
) r
"""


def _when(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True))


def _json(name: str, default: str) -> sa.Column:
    return sa.Column(name, pg.JSONB, nullable=False, server_default=sa.text(f"'{default}'::jsonb"))


def upgrade() -> None:
    op.create_table(
        "product_edits",
        sa.Column("product_id", sa.BigInteger, sa.ForeignKey("public.products.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("title", sa.Text), sa.Column("description", sa.Text),
        sa.Column("price", sa.Numeric(12, 2)), _when("price_checked_at"), sa.Column("in_stock", sa.Boolean),
        sa.Column("category_id", sa.Integer, sa.ForeignKey("public.categories.id")),
        sa.Column("width_cm", sa.Numeric(6, 1)), sa.Column("depth_cm", sa.Numeric(6, 1)), sa.Column("height_cm", sa.Numeric(6, 1)),
        sa.Column("color", sa.Text), sa.Column("material", sa.Text), sa.Column("product_url", sa.Text),
        sa.Column("components", pg.JSONB),
        _json("about", "{}"),
        sa.Column("accepted_reasons", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("updated_by", sa.Text),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        _when("deleted_at"), sa.Column("deleted_by", sa.Text),
        sa.CheckConstraint("num_nonnulls(width_cm, depth_cm, height_cm) IN (0, 3)", name=op.f("ck_product_edits_whole_size")),
        sa.CheckConstraint("(price IS NULL) = (price_checked_at IS NULL)", name=op.f("ck_product_edits_dated_price")),
        sa.CheckConstraint("price IS NULL OR price > 0", name=op.f("ck_product_edits_price")),
        sa.CheckConstraint("width_cm IS NULL OR least(width_cm, depth_cm, height_cm) > 0", name=op.f("ck_product_edits_size")),
        schema="studio",
    )
    op.execute(VIEW)
    op.create_table(
        "activity",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.Column("who", sa.Text, nullable=False), sa.Column("what", sa.Text, nullable=False),
        sa.Column("product_id", sa.BigInteger), sa.Column("ref", sa.Text), sa.Column("title", sa.Text),
        sa.Column("before", pg.JSONB), sa.Column("after", pg.JSONB),
        schema="studio",
    )
    op.create_index("ix_activity_product_id", "activity", ["product_id"], schema="studio")
    op.create_index("ix_activity_at", "activity", ["at"], schema="studio")
    op.create_table(
        "settings",
        sa.Column("name", sa.Text, primary_key=True), sa.Column("value", pg.JSONB, nullable=False),
        sa.Column("updated_by", sa.Text),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        schema="studio",
    )
    for table in BIN:
        op.add_column(table, _when("deleted_at"), schema="studio")
        op.add_column(table, sa.Column("deleted_by", sa.Text), schema="studio")
    op.add_column("product_pictures", sa.Column("origin", sa.Text, nullable=False, server_default=sa.text("'store'")), schema="studio")
    for name in ("file_name", "added_by", "mark"):
        op.add_column("product_pictures", sa.Column(name, sa.Text), schema="studio")
    op.create_check_constraint(op.f("ck_product_pictures_origin"), "product_pictures", "origin IN ('store', 'upload')", schema="studio")
    op.create_check_constraint(op.f("ck_product_pictures_mark"), "product_pictures", "mark IN ('side', 'not_this')", schema="studio")
    op.add_column("assets", sa.Column("uploaded_by", sa.Text), schema="studio")
    op.add_column("publications", sa.Column("action", sa.Text, nullable=False, server_default=sa.text("'publish'")), schema="studio")
    op.add_column("publications", _json("leftovers", "[]"), schema="studio")
    op.create_check_constraint(op.f("ck_publications_action"), "publications",
                               "action IN ('publish', 'refresh', 'hide', 'show', 'delete')", schema="studio")  # fmt: skip


def downgrade() -> None:
    kept = op.get_bind().execute(sa.text(
        "SELECT (SELECT count(*) FROM studio.product_edits WHERE about <> '{}'::jsonb) "
        "+ (SELECT count(*) FROM public.products p JOIN public.stores s ON s.id = p.store_id WHERE s.slug = 'own') "
        "+ (SELECT count(*) FROM studio.product_pictures WHERE origin = 'upload')"
    )).scalar()  # fmt: skip
    if kept:
        raise RuntimeError(f"{kept} change(s), added products or uploads were made by people; they are not deleted for you")
    op.drop_constraint(op.f("ck_publications_action"), "publications", schema="studio")
    for name in ("leftovers", "action"):
        op.drop_column("publications", name, schema="studio")
    op.drop_column("assets", "uploaded_by", schema="studio")
    for name in ("ck_product_pictures_mark", "ck_product_pictures_origin"):
        op.drop_constraint(op.f(name), "product_pictures", schema="studio")
    for name in ("mark", "added_by", "file_name", "origin"):
        op.drop_column("product_pictures", name, schema="studio")
    for table in BIN:
        op.drop_column(table, "deleted_by", schema="studio")
        op.drop_column(table, "deleted_at", schema="studio")
    op.drop_table("settings", schema="studio")
    op.drop_index("ix_activity_at", "activity", schema="studio")
    op.drop_index("ix_activity_product_id", "activity", schema="studio")
    op.drop_table("activity", schema="studio")
    op.execute("DROP VIEW studio.products")
    op.drop_table("product_edits", schema="studio")
