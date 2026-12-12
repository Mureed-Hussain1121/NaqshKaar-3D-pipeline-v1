"""studio schema: API keys, engines, workers, generation jobs, job inputs, assets

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

S = "studio"
NOW = sa.text("now()")
UUID_DEFAULT = sa.text("gen_random_uuid()")
EMPTY_JSON = sa.text("'{}'::jsonb")


def _in(column, values):
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    if not op.get_bind().execute(sa.text("SELECT to_regclass('public.products')")).scalar():
        raise RuntimeError(
            "public.products does not exist. The dashboard works on the catalogue scraper's "
            "database: run the scraper's migrations first (catalogue-scraper: alembic upgrade head) "
            "and check DATABASE_URL in backend/.env."
        )

    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("scope", ("worker", "admin")), name="ck_api_keys_scope"),
        sa.UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
        schema=S,
    )

    op.create_table(
        "engines",
        sa.Column("code", sa.Text, primary_key=True),
        sa.Column("display_name", sa.Text, nullable=False),
        sa.Column("supports_multi_image", sa.Boolean, server_default=sa.false(), nullable=False),
        sa.Column("max_input_images", sa.SmallInteger, server_default=sa.text("1"), nullable=False),
        sa.Column("min_vram_gb", sa.SmallInteger),
        sa.Column("default_params", pg.JSONB, server_default=EMPTY_JSON, nullable=False),
        sa.Column("is_enabled", sa.Boolean, server_default=sa.true(), nullable=False),
        sa.Column("sort_order", sa.Integer, server_default=sa.text("100"), nullable=False),
        sa.Column("notes", sa.Text),
        sa.CheckConstraint("max_input_images BETWEEN 1 AND 8", name="ck_engines_max_input_images"),
        schema=S,
    )

    op.create_table(
        "workers",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("engines", pg.ARRAY(sa.Text), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("hostname", sa.Text),
        sa.Column("gpu_name", sa.Text),
        sa.Column("gpu_vram_gb", sa.Numeric(6, 1)),
        sa.Column("version", sa.Text),
        sa.Column("api_key_id", sa.Integer,
                  sa.ForeignKey(f"{S}.api_keys.id", ondelete="SET NULL",
                                name="fk_workers_api_key_id_api_keys")),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        schema=S,
    )

    job_statuses = ("queued", "claimed", "running", "uploaded", "succeeded", "failed", "cancelled")
    op.create_table(
        "generation_jobs",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=UUID_DEFAULT),
        # Cross-schema FK. The scraper never deletes a product, so this can never block it.
        sa.Column("product_id", sa.BigInteger,
                  sa.ForeignKey("public.products.id", name="fk_generation_jobs_product_id_products"),
                  nullable=False),
        sa.Column("engine_code", sa.Text,
                  sa.ForeignKey(f"{S}.engines.code", name="fk_generation_jobs_engine_code_engines"),
                  nullable=False),
        sa.Column("status", sa.Text, server_default=sa.text("'queued'"), nullable=False),
        sa.Column("priority", sa.SmallInteger, server_default=sa.text("0"), nullable=False),
        sa.Column("params", pg.JSONB, server_default=EMPTY_JSON, nullable=False),
        sa.Column("attempts", sa.SmallInteger, server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.SmallInteger, server_default=sa.text("2"), nullable=False),
        sa.Column("worker_id", sa.Text,
                  sa.ForeignKey(f"{S}.workers.id", ondelete="SET NULL",
                                name="fk_generation_jobs_worker_id_workers")),
        sa.Column("progress", sa.Float, server_default=sa.text("0"), nullable=False),
        sa.Column("target_width_cm", sa.Numeric(7, 1)),
        sa.Column("target_depth_cm", sa.Numeric(7, 1)),
        sa.Column("target_height_cm", sa.Numeric(7, 1)),
        sa.Column("dimension_source", sa.Text),
        sa.Column("runtime_meta", pg.JSONB, server_default=EMPTY_JSON, nullable=False),
        sa.Column("error_message", sa.Text),
        sa.Column("log", sa.Text, server_default=sa.text("''"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("status", job_statuses), name="ck_generation_jobs_status"),
        sa.CheckConstraint("progress BETWEEN 0 AND 100", name="ck_generation_jobs_progress"),
        schema=S,
    )
    op.create_index("ix_generation_jobs_queue", "generation_jobs",
                    ["status", "priority", "created_at"], schema=S)
    op.create_index("ix_generation_jobs_product_id", "generation_jobs", ["product_id"], schema=S)

    op.create_table(
        "job_inputs",
        sa.Column("job_id", pg.UUID(as_uuid=True),
                  sa.ForeignKey(f"{S}.generation_jobs.id", ondelete="CASCADE",
                                name="fk_job_inputs_job_id_generation_jobs"),
                  primary_key=True),
        sa.Column("position", sa.SmallInteger, primary_key=True),
        # No FK on purpose: the scraper deletes image rows that leave a product on every re-scrape.
        sa.Column("product_image_id", sa.BigInteger),
        sa.Column("source_url", sa.Text, nullable=False),
        sa.Column("stored_path", sa.Text, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("width_px", sa.Integer, nullable=False),
        sa.Column("height_px", sa.Integer, nullable=False),
        sa.Column("view_angle", sa.Text, server_default=sa.text("'unknown'"), nullable=False),
        sa.Column("role", sa.Text, server_default=sa.text("'gallery'"), nullable=False),
        sa.CheckConstraint(_in("role", ("primary", "gallery")), name="ck_job_inputs_role"),
        schema=S,
    )

    asset_statuses = ("received", "checking", "in_review", "needs_correction", "approved",
                      "rejected", "stale")
    op.create_table(
        "assets",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=UUID_DEFAULT),
        sa.Column("product_id", sa.BigInteger,
                  sa.ForeignKey("public.products.id", name="fk_assets_product_id_products"),
                  nullable=False),
        sa.Column("job_id", pg.UUID(as_uuid=True),
                  sa.ForeignKey(f"{S}.generation_jobs.id", ondelete="SET NULL",
                                name="fk_assets_job_id_generation_jobs")),
        sa.Column("engine_code", sa.Text),
        sa.Column("status", sa.Text, server_default=sa.text("'received'"), nullable=False),
        sa.Column("glb_path", sa.Text, nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("target_width_cm", sa.Numeric(7, 1)),
        sa.Column("target_depth_cm", sa.Numeric(7, 1)),
        sa.Column("target_height_cm", sa.Numeric(7, 1)),
        sa.Column("runtime_meta", pg.JSONB, server_default=EMPTY_JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.CheckConstraint(_in("status", asset_statuses), name="ck_assets_status"),
        sa.UniqueConstraint("job_id", name="uq_assets_job_id"),
        schema=S,
    )
    op.create_index("ix_assets_product_id", "assets", ["product_id"], schema=S)


def downgrade() -> None:
    for table in ("assets", "job_inputs", "generation_jobs", "workers", "engines", "api_keys"):
        op.drop_table(table, schema=S)
