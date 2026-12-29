"""A price the store does not say any more keeps the day it was last seen, also after a person refused the new one: the scraper
writes that day to `attributes.price_seen` (its db/repository.py, `price_day`).

Revision ID: 0014
Revises: 0013
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

BEFORE = """CASE WHEN e.price IS NOT NULL THEN e.price_checked_at
            ELSE coalesce((p.attributes->'held'->'price'->>'old_seen')::timestamptz, p.last_scraped_at) END AS price_checked_at"""
AS_SEEN = """CASE WHEN e.price IS NOT NULL THEN e.price_checked_at
            ELSE coalesce((p.attributes->'held'->'price'->>'old_seen')::timestamptz,
                          (p.attributes->>'price_seen')::timestamptz, p.last_scraped_at) END AS price_checked_at"""

VIEW = """
CREATE OR REPLACE VIEW studio.products AS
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
       @PRICE_DAY@,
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


def upgrade() -> None:
    op.execute(VIEW.replace("@PRICE_DAY@", AS_SEEN))


def downgrade() -> None:
    op.execute(VIEW.replace("@PRICE_DAY@", BEFORE))
