"""Add pending_checkouts table for encrypted multi-turn checkout confirmation.

Additive, non-destructive migration.

Revision ID: 0003_pending_checkouts
Revises: 0002_order_status_accepted
Create Date: 2026-12-24
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_pending_checkouts"
down_revision: Union[str, None] = "0002_order_status_accepted"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JsonPayload = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "pending_checkouts",
        sa.Column("conversation_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("preview_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("encrypted_confirmation_id", sa.Text(), nullable=False),
        sa.Column("cart_version", sa.Integer(), nullable=False),
        sa.Column("profile_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("total_amount", sa.Integer(), nullable=False),
        sa.Column("requires_high_value_ack", sa.Boolean(), nullable=False),
        sa.Column("normal_confirmed", sa.Boolean(), nullable=False),
        sa.Column("high_value_acknowledged", sa.Boolean(), nullable=False),
        sa.Column("preview_summary_json", JsonPayload, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name="fk_pending_checkouts_conversation_id_conversations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["preview_id"],
            ["order_previews.id"],
            name="fk_pending_checkouts_preview_id_order_previews",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_pending_checkouts_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("conversation_id", name="pk_pending_checkouts"),
    )
    op.create_index("ix_pending_checkouts_user_id", "pending_checkouts", ["user_id"])
    op.create_index("ix_pending_checkouts_expires_at", "pending_checkouts", ["expires_at"])


def downgrade() -> None:
    op.drop_table("pending_checkouts")
