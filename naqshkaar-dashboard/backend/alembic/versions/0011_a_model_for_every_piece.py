"""A set gets one model per piece: pictures, jobs and models say which piece they belong to (NULL: the product itself,
which for a set is its main piece). One picture is chosen per piece.

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

TABLES = ("generation_jobs", "product_pictures", "assets")
CHOSEN = "ix_product_pictures_chosen"
ORIGIN = "ck_product_pictures_origin"


def _origins(values: str) -> None:
    op.drop_constraint(op.f(ORIGIN), "product_pictures", schema="studio")
    op.create_check_constraint(op.f(ORIGIN), "product_pictures", f"origin IN ({values})", schema="studio")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("piece", sa.Text), schema="studio")
    op.drop_index(CHOSEN, "product_pictures", schema="studio")
    op.execute(f"CREATE UNIQUE INDEX {CHOSEN} ON studio.product_pictures (product_id, coalesce(piece, '')) WHERE chosen")
    _origins("'store', 'upload', 'set'")  # set: a piece cut out of the photo of the whole set


def downgrade() -> None:
    # without the column a piece's model would pass for the whole product's: they go to the bin, where nothing uses them
    op.execute("UPDATE studio.generation_jobs SET status = 'cancelled', finished_at = now() "
               "WHERE piece IS NOT NULL AND status IN ('queued', 'claimed', 'running')")  # fmt: skip
    for table in TABLES:
        op.execute(f"UPDATE studio.{table} SET deleted_at = coalesce(deleted_at, now()), "
                   "deleted_by = coalesce(deleted_by, 'downgrade to 0010') WHERE piece IS NOT NULL")  # fmt: skip
    op.execute("UPDATE studio.product_pictures SET chosen = false WHERE piece IS NOT NULL")
    op.execute("UPDATE studio.product_pictures SET origin = 'upload' WHERE origin = 'set'")
    _origins("'store', 'upload'")
    op.drop_index(CHOSEN, "product_pictures", schema="studio")
    op.execute(f"CREATE UNIQUE INDEX {CHOSEN} ON studio.product_pictures (product_id) WHERE chosen")
    for table in TABLES:
        op.drop_column(table, "piece", schema="studio")
