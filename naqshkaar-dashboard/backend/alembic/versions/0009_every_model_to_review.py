"""Tasks, the notes a person approved a model with, and models that waited only because of a check that is a note now.

A model refused for its proportions, colours or loose pieces, and one whose file for the app our own tool could not make,
goes to review: a person decides by eye. Nothing is approved. A broken file stays refused.

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

NOTES_NOW = ("scale_distortion", "loose_pieces", "colour_match", "web_file", "file_size")


def upgrade() -> None:
    op.add_column("assets", sa.Column("approved_with", pg.JSONB), schema="studio")
    op.create_table(
        "tasks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("key", sa.Text),
        sa.Column("params", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'queued'")),
        sa.Column("progress", sa.Float, nullable=False, server_default=sa.text("0")),
        sa.Column("message", sa.Text),
        sa.Column("finished_items", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("result", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("error", sa.Text),
        sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("created_by", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('queued', 'running', 'done', 'failed', 'cancelled')", name=op.f("ck_tasks_status")),
        schema="studio",
    )
    op.create_index("ix_tasks_queue", "tasks", ["status", "created_at"], schema="studio")
    conn = op.get_bind()
    codes = ", ".join(f"'{c}'" for c in NOTES_NOW)
    conn.execute(sa.text(f"""
        UPDATE studio.assets a SET status = 'in_review', updated_at = now()
        WHERE a.status = 'needs_correction' AND a.fit_path IS NOT NULL AND jsonb_array_length(a.checks) > 0
          AND NOT EXISTS (
            SELECT 1 FROM jsonb_array_elements(a.checks) c
            WHERE c->>'outcome' = 'fail' AND (c->>'required')::boolean AND c->>'code' NOT IN ({codes}))
    """))  # noqa: S608 - our own constants
    conn.execute(sa.text(f"""
        UPDATE studio.assets a SET checks = (
            SELECT jsonb_agg(CASE WHEN c->>'code' IN ({codes}) THEN c || jsonb_build_object('required', false,
                'outcome', CASE WHEN c->>'outcome' = 'fail' THEN 'warn' ELSE c->>'outcome' END) ELSE c END ORDER BY n)
            FROM jsonb_array_elements(a.checks) WITH ORDINALITY AS x(c, n))
        WHERE jsonb_array_length(a.checks) > 0
    """))  # noqa: S608


def downgrade() -> None:
    op.drop_index("ix_tasks_queue", "tasks", schema="studio")
    op.drop_table("tasks", schema="studio")
    op.drop_column("assets", "approved_with", schema="studio")
