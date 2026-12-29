"""Which version of the model tool made a model's file for the app.

Only adds a column. Files that are there keep an empty one: they count as made by an older tool, whose colours were
wrong (2026-12-21), and are made again before they are used.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("web_version", sa.Text()), schema="studio")


def downgrade() -> None:
    op.drop_column("assets", "web_version", schema="studio")
