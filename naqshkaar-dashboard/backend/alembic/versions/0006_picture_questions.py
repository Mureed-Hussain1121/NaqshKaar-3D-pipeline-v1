"""Which pictures an AI made, and what a person confirmed about a picture.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("product_pictures", sa.Column("ai_mark", sa.Text()), schema="studio")
    op.add_column("product_pictures", sa.Column("confirmed", pg.JSONB, server_default=sa.text("'{}'::jsonb"),
                                                nullable=False), schema="studio")


def downgrade() -> None:
    answered = op.get_bind().execute(
        sa.text("SELECT count(*) FROM studio.product_pictures WHERE confirmed <> '{}'::jsonb")
    ).scalar()
    if answered:
        raise RuntimeError(f"{answered} picture(s) carry a person's answers; they are not deleted for you")
    op.drop_column("product_pictures", "confirmed", schema="studio")
    op.drop_column("product_pictures", "ai_mark", schema="studio")
