"""model checks and review on assets; publications to Supabase

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

S = "studio"


def upgrade() -> None:
    for column in (
        sa.Column("fit_path", sa.Text),  # the file scaled to the product's real size
        sa.Column("checks", pg.JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("fitted_extents_m", pg.JSONB),
        sa.Column("scale_factors", pg.JSONB),
        sa.Column("distortion", sa.Float),
        sa.Column("yaw_deg", sa.SmallInteger, server_default=sa.text("0"), nullable=False),
        sa.Column("auto_yaw_deg", sa.SmallInteger, server_default=sa.text("0"), nullable=False),
        sa.Column("triangles", sa.Integer),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("check_error", sa.Text),
        sa.Column("review_note", sa.Text),
        sa.Column("reviewed_by", sa.Text),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("assets", column, schema=S)
    op.create_index("ix_assets_status", "assets", ["status"], schema=S)

    op.create_table(
        "publications",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("product_id", sa.BigInteger,
                  sa.ForeignKey("public.products.id", name="fk_publications_product_id_products"),
                  nullable=False),
        sa.Column("asset_id", pg.UUID(as_uuid=True),
                  sa.ForeignKey(f"{S}.assets.id", ondelete="SET NULL",
                                name="fk_publications_asset_id_assets")),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("supabase_id", sa.Text),  # the row this dashboard created in Supabase
        sa.Column("model_path", sa.Text),
        sa.Column("thumbnail_path", sa.Text),
        sa.Column("payload", pg.JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("error", sa.Text),
        sa.Column("published_by", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('published', 'failed', 'skipped')", name="ck_publications_status"),
        schema=S,
    )
    op.create_index("ix_publications_product_id", "publications", ["product_id"], schema=S)


def downgrade() -> None:
    op.drop_table("publications", schema=S)
    op.drop_index("ix_assets_status", table_name="assets", schema=S)
    for name in ("fit_path", "checks", "fitted_extents_m", "scale_factors", "distortion", "yaw_deg",
                 "auto_yaw_deg", "triangles", "checked_at", "check_error", "review_note",
                 "reviewed_by", "reviewed_at"):
        op.drop_column("assets", name, schema=S)
