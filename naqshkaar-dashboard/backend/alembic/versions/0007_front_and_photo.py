"""Who confirmed a model's front, how well it matches its photo, and an accepted colour correction.

Only adds: three columns that start empty. Nothing that is there is read, changed or moved.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("front_confirmed_by", sa.Text()), schema="studio")
    op.add_column("assets", sa.Column("photo_match", pg.JSONB), schema="studio")
    op.add_column("assets", sa.Column("paint", pg.JSONB), schema="studio")


def downgrade() -> None:
    kept = op.get_bind().execute(
        sa.text("SELECT count(*) FROM studio.assets WHERE front_confirmed_by IS NOT NULL OR paint IS NOT NULL")
    ).scalar()
    if kept:
        raise RuntimeError(f"{kept} model(s) carry a person's decisions; they are not deleted for you")
    for name in ("paint", "photo_match", "front_confirmed_by"):
        op.drop_column("assets", name, schema="studio")
