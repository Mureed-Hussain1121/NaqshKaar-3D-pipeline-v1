"""sessions: browsers signed in to the web UI with an admin key

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column(
            "api_key_id",
            sa.Integer,
            sa.ForeignKey("studio.api_keys.id", ondelete="CASCADE",
                          name="fk_sessions_api_key_id_api_keys"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
        schema="studio",
    )


def downgrade() -> None:
    op.drop_table("sessions", schema="studio")
