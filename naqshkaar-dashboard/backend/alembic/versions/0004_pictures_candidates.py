"""pictures with their cut-outs, several candidates per job, the light file for the app

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

S = "studio"


def _drop_check(table: str, about: str) -> None:
    """Drop the check on `about`, whatever the naming convention called it."""
    for constraint in sa.inspect(op.get_bind()).get_check_constraints(table, schema=S):
        if about in constraint["sqltext"]:
            op.drop_constraint(op.f(constraint["name"]), table, schema=S)


def upgrade() -> None:
    op.create_table(
        "product_pictures",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("product_id", sa.BigInteger,
                  sa.ForeignKey("public.products.id", name="fk_product_pictures_product_id_products"),
                  nullable=False),
        sa.Column("source_url", sa.Text, nullable=False),
        sa.Column("position", sa.SmallInteger, server_default=sa.text("0"), nullable=False),
        sa.Column("listed", sa.Boolean, server_default=sa.text("true"), nullable=False),
        sa.Column("stored_path", sa.Text),
        sa.Column("sha256", sa.String(64)),
        sa.Column("width_px", sa.Integer),
        sa.Column("height_px", sa.Integer),
        sa.Column("scores", pg.JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("score", sa.Float),
        sa.Column("mask_path", sa.Text),
        sa.Column("cutout_path", sa.Text),
        sa.Column("cutout_meta", pg.JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("chosen", sa.Boolean, server_default=sa.text("false"), nullable=False),
        sa.Column("chosen_by", sa.Text),  # null: the dashboard preselected it
        sa.Column("accepted_by", sa.Text),  # a person looked at this cut-out and accepted it
        sa.Column("error", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("product_id", "source_url", name="uq_product_pictures_product_id"),
        schema=S,
    )
    op.create_index("ix_product_pictures_chosen", "product_pictures", ["product_id"], unique=True,
                    schema=S, postgresql_where=sa.text("chosen"))

    op.create_table(
        "selected_products",
        sa.Column("product_id", sa.BigInteger,
                  sa.ForeignKey("public.products.id", name="fk_selected_products_product_id_products"),
                  primary_key=True),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        schema=S,
    )

    op.add_column("generation_jobs", sa.Column("protocol", sa.SmallInteger, server_default=sa.text("1"),
                                               nullable=False), schema=S)
    op.add_column("generation_jobs", sa.Column("candidates", sa.SmallInteger, server_default=sa.text("1"),
                                               nullable=False), schema=S)
    op.add_column("generation_jobs", sa.Column("picture_id", sa.Integer, sa.ForeignKey(
        f"{S}.product_pictures.id", ondelete="SET NULL", name="fk_generation_jobs_picture_id_product_pictures")),
        schema=S)
    op.create_check_constraint(op.f("ck_generation_jobs_candidates"), "generation_jobs",
                               "candidates BETWEEN 1 AND 8", schema=S)

    _drop_check("job_inputs", "role")
    op.create_check_constraint(op.f("ck_job_inputs_role"), "job_inputs",
                               "role IN ('primary', 'gallery', 'cutout')", schema=S)

    for column in (
        sa.Column("candidate", sa.SmallInteger, server_default=sa.text("0"), nullable=False),
        sa.Column("picture_id", sa.Integer, sa.ForeignKey(
            f"{S}.product_pictures.id", ondelete="SET NULL", name="fk_assets_picture_id_product_pictures")),
        sa.Column("worker_web_path", sa.Text),  # the light file a v2 worker sent, if any
        sa.Column("web_path", sa.Text),  # the light file the app gets, built from the fitted model
        sa.Column("web_size_bytes", sa.BigInteger),
        sa.Column("web_triangles", sa.Integer),
        sa.Column("worker_scores", pg.JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("metrics", pg.JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("reject_reason", sa.Text),
        sa.Column("stretch_confirmed_by", sa.Text),
    ):
        op.add_column("assets", column, schema=S)
    # one job may bring several models now
    unique = sa.inspect(op.get_bind()).get_unique_constraints("assets", schema=S)
    for constraint in unique:
        if constraint["column_names"] == ["job_id"]:
            op.drop_constraint(op.f(constraint["name"]), "assets", schema=S)
    op.create_unique_constraint(op.f("uq_assets_job_id_candidate"), "assets", ["job_id", "candidate"], schema=S)


def downgrade() -> None:
    conn = op.get_bind()
    extra = conn.execute(sa.text(f"SELECT count(*) FROM {S}.assets WHERE candidate > 0")).scalar()
    cutouts = conn.execute(sa.text(f"SELECT count(*) FROM {S}.job_inputs WHERE role = 'cutout'")).scalar()
    if extra or cutouts:
        raise RuntimeError(
            f"{extra} extra candidate(s) and {cutouts} cut-out input(s) do not fit revision 0003; "
            "they are not deleted for you"
        )
    op.drop_constraint(op.f("uq_assets_job_id_candidate"), "assets", schema=S)
    op.create_unique_constraint(op.f("uq_assets_job_id"), "assets", ["job_id"], schema=S)
    for name in ("stretch_confirmed_by", "reject_reason", "metrics", "worker_scores", "web_triangles",
                 "web_size_bytes", "web_path", "worker_web_path", "picture_id", "candidate"):
        op.drop_column("assets", name, schema=S)
    _drop_check("job_inputs", "role")
    op.create_check_constraint(op.f("ck_job_inputs_role"), "job_inputs", "role IN ('primary', 'gallery')", schema=S)
    _drop_check("generation_jobs", "candidates")
    for name in ("picture_id", "candidates", "protocol"):
        op.drop_column("generation_jobs", name, schema=S)
    op.drop_table("selected_products", schema=S)
    op.drop_table("product_pictures", schema=S)
