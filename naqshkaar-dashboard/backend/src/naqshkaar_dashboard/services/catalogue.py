"""Reading the scraped catalogue, joined with each product's 3D state.

`status_3d` is derived, never stored, so it can never disagree with the jobs and models it summarises:
    generating        a job is queued or running, or a new model is being checked
    published         the approved model is in Supabase (Naqshkaar shows it)
    approved          a person approved a model; not published yet
    model_ready       a checked model waits for a person's review
    needs_correction  the model failed a check, or the product's size changed since
    failed            the latest job failed and there is no model
    none              nothing has been tried yet (or every model was rejected)
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import RowMapping, text
from sqlalchemy.orm import Session

STATUSES_3D = (
    "none", "generating", "model_ready", "needs_correction", "failed", "approved", "published",
)

_CTE = """
WITH latest_job AS (
    SELECT DISTINCT ON (product_id) product_id, status
    FROM studio.generation_jobs ORDER BY product_id, created_at DESC
), latest_asset AS (
    -- of the latest try; when it brought several candidates, the one a person should look at first
    SELECT DISTINCT ON (a.product_id) a.product_id, a.id, a.status
    FROM studio.assets a LEFT JOIN studio.generation_jobs j ON j.id = a.job_id
    ORDER BY a.product_id, coalesce(j.created_at, a.created_at) DESC,
             array_position(ARRAY['approved', 'in_review', 'received', 'checking', 'needs_correction', 'stale',
                                  'rejected'], a.status),
             (a.metrics->>'score')::float DESC NULLS LAST, a.candidate
), approved AS (
    SELECT DISTINCT ON (product_id) product_id, id
    FROM studio.assets WHERE status = 'approved'
    ORDER BY product_id, reviewed_at DESC NULLS LAST, created_at DESC
), published AS (
    SELECT DISTINCT ON (product_id) product_id, asset_id
    FROM studio.publications WHERE status = 'published'
    ORDER BY product_id, created_at DESC
), active_jobs AS (
    SELECT product_id, count(*) AS n FROM studio.generation_jobs
    WHERE status IN ('queued', 'claimed', 'running') GROUP BY product_id
), catalogue AS (
    SELECT p.id, p.title, p.brand, p.price, p.currency, p.in_stock,
           p.width_cm, p.depth_cm, p.height_cm, p.dimension_source, p.dimension_confidence,
           p.placement_type, p.needs_review, p.review_reasons, p.product_url, p.is_active,
           p.color, p.material, p.style, p.source_product_id, p.category_source,
           p.model_status, p.needs_model_refresh, p.first_seen_at, p.last_scraped_at, p.updated_at,
           c.slug AS category_slug, c.name AS category_name,
           s.slug AS store_slug, s.name AS store_name,
           pi.source_url AS primary_image_url,
           (SELECT count(*) FROM public.product_images i WHERE i.product_id = p.id) AS image_count,
           la.id AS latest_asset_id,
           CASE
               WHEN coalesce(aj.n, 0) > 0 OR la.status IN ('received', 'checking') THEN 'generating'
               WHEN ap.id IS NOT NULL AND pub.asset_id = ap.id THEN 'published'
               WHEN ap.id IS NOT NULL THEN 'approved'
               WHEN la.status = 'in_review' THEN 'model_ready'
               WHEN la.status IN ('needs_correction', 'stale') THEN 'needs_correction'
               WHEN lj.status = 'failed' THEN 'failed'
               ELSE 'none'
           END AS status_3d
    FROM public.products p
    JOIN public.stores s ON s.id = p.store_id
    LEFT JOIN public.categories c ON c.id = p.category_id
    LEFT JOIN public.product_images pi ON pi.product_id = p.id AND pi.is_primary
    LEFT JOIN latest_job lj ON lj.product_id = p.id
    LEFT JOIN latest_asset la ON la.product_id = p.id
    LEFT JOIN active_jobs aj ON aj.product_id = p.id
    LEFT JOIN approved ap ON ap.product_id = p.id
    LEFT JOIN published pub ON pub.product_id = p.id
)
"""

# Sort keys the UI may ask for -> SQL. Anything else is refused, never interpolated.
SORTS = {
    "title": "title",
    "category": "category_name",
    "price": "price",
    "width": "width_cm",
    "status_3d": "status_3d",
    "last_scraped": "last_scraped_at",
    "updated": "updated_at",
}


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _num(value: Any) -> float | None:
    return float(value) if value is not None else None


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def summary(row: RowMapping) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "brand": row["brand"],
        "store": {"slug": row["store_slug"], "name": row["store_name"]},
        "category": (
            {"slug": row["category_slug"], "name": row["category_name"]}
            if row["category_slug"]
            else None
        ),
        "category_source": row["category_source"],
        "price": _num(row["price"]),
        "currency": row["currency"],
        "in_stock": row["in_stock"],
        "dimensions": {
            "width_cm": _num(row["width_cm"]),
            "depth_cm": _num(row["depth_cm"]),
            "height_cm": _num(row["height_cm"]),
            "source": row["dimension_source"],
            "confidence": row["dimension_confidence"],
        },
        "placement_type": row["placement_type"],
        "color": row["color"],
        "material": row["material"],
        "style": row["style"],
        "needs_review": row["needs_review"],
        "review_reasons": list(row["review_reasons"] or []),
        "product_url": row["product_url"],
        "source_product_id": row["source_product_id"],
        "is_active": row["is_active"],
        "primary_image_url": row["primary_image_url"],
        "image_count": row["image_count"],
        "status_3d": row["status_3d"],
        "latest_asset_id": str(row["latest_asset_id"]) if row["latest_asset_id"] else None,
        "model_status": row["model_status"],
        "needs_model_refresh": row["needs_model_refresh"],
        "first_seen_at": _iso(row["first_seen_at"]),
        "last_scraped_at": _iso(row["last_scraped_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


def list_products(
    db: Session,
    *,
    search: str | None = None,
    category: str | None = None,
    status_3d: str | None = None,
    needs_review: bool | None = None,
    include_inactive: bool = False,
    sort: str = "title",
    descending: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    where, params = [], {}
    if not include_inactive:
        where.append("is_active")
    if search:
        where.append("title ILIKE :q ESCAPE '\\'")
        params["q"] = f"%{_escape_like(search.strip())}%"
    if category == "unmapped":
        where.append("category_slug IS NULL")
    elif category:
        where.append("category_slug = :category")
        params["category"] = category
    if status_3d:
        where.append("status_3d = :status_3d")
        params["status_3d"] = status_3d
    if needs_review is not None:
        where.append("needs_review = :needs_review")
        params["needs_review"] = needs_review
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    order = f"{SORTS[sort]} {'DESC' if descending else 'ASC'} NULLS LAST, id"
    total = db.execute(text(f"{_CTE} SELECT count(*) FROM catalogue {clause}"), params).scalar_one()
    rows = (
        db.execute(
            text(f"{_CTE} SELECT * FROM catalogue {clause} ORDER BY {order} LIMIT :limit OFFSET :offset"),
            {**params, "limit": limit, "offset": offset},
        )
        .mappings()
        .all()
    )
    return total, [summary(r) for r in rows]


def get_product(db: Session, product_id: int) -> dict[str, Any] | None:
    row = (
        db.execute(text(f"{_CTE} SELECT * FROM catalogue WHERE id = :id"), {"id": product_id})
        .mappings()
        .first()
    )
    if row is None:
        return None
    out = summary(row)
    extra = (
        db.execute(
            text("SELECT description, attributes FROM public.products WHERE id = :id"),
            {"id": product_id},
        )
        .mappings()
        .one()
    )
    out["description"] = extra["description"]
    out["attributes"] = extra["attributes"] or {}
    out["images"] = [
        dict(r)
        for r in db.execute(
            text(
                "SELECT id, source_url, position, is_primary FROM public.product_images "
                "WHERE product_id = :id ORDER BY position"
            ),
            {"id": product_id},
        ).mappings()
    ]
    return out


def stats(db: Session) -> dict[str, Any]:
    row = (
        db.execute(
            text(
                f"""{_CTE}
                SELECT count(*) AS products,
                       count(*) FILTER (WHERE needs_review) AS needs_review,
                       count(*) FILTER (WHERE status_3d = 'none') AS no_model,
                       count(*) FILTER (WHERE status_3d = 'generating') AS generating,
                       count(*) FILTER (WHERE status_3d = 'model_ready') AS model_ready,
                       count(*) FILTER (WHERE status_3d = 'failed') AS failed,
                       count(*) FILTER (WHERE status_3d = 'needs_correction') AS needs_correction,
                       count(*) FILTER (WHERE status_3d = 'approved') AS approved,
                       count(*) FILTER (WHERE status_3d = 'published') AS published
                FROM catalogue WHERE is_active"""
            )
        )
        .mappings()
        .one()
    )
    return dict(row)


def leaf_categories(db: Session) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            """
            SELECT c.slug, c.name, count(p.id) FILTER (WHERE p.is_active) AS products
            FROM public.categories c
            LEFT JOIN public.products p ON p.category_id = c.id
            WHERE NOT EXISTS (SELECT 1 FROM public.categories ch WHERE ch.parent_id = c.id)
            GROUP BY c.slug, c.name
            ORDER BY c.name
            """
        )
    ).mappings()
    return [dict(r) for r in rows]
