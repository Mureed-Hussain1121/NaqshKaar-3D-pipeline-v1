"""What bedding a person put on a bed's model: {colour, pillows, add_mattress, mattress, for, by, at}. NULL: none.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("bedding", pg.JSONB), schema="studio")


def downgrade() -> None:
    # the app's file of a dressed bed cannot be told from a bare one afterwards: it is made again
    op.execute("UPDATE studio.assets SET web_version = NULL WHERE bedding IS NOT NULL")
    op.drop_column("assets", "bedding", schema="studio")
