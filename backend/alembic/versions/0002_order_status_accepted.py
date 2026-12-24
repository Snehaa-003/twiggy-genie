"""Rename order lifecycle status CONFIRMED -> ACCEPTED.

Non-destructive migration: converts any existing 'CONFIRMED' rows (if present)
to 'ACCEPTED' and replaces the CHECK constraints on orders and order_events.

Revision ID: 0002_order_status_accepted
Revises: 0001_initial_schema
Create Date: 2026-12-23
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_order_status_accepted"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_CHECK = (
    "status IN ('PLACED', 'CONFIRMED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')"
)
NEW_CHECK = (
    "status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')"
)


def _replace_check(table: str, constraint_name: str, new_expr: str) -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_constraint(constraint_name, type_="check")
            batch_op.create_check_constraint(constraint_name, new_expr)
    else:
        op.drop_constraint(constraint_name, table, type_="check")
        op.create_check_constraint(constraint_name, table, new_expr)


def upgrade() -> None:
    op.execute(sa.text("UPDATE orders SET status = 'ACCEPTED' WHERE status = 'CONFIRMED'"))
    op.execute(sa.text("UPDATE order_events SET status = 'ACCEPTED' WHERE status = 'CONFIRMED'"))
    _replace_check("orders", "ck_orders_status_valid", NEW_CHECK)
    _replace_check("order_events", "ck_order_events_status_valid", NEW_CHECK)


def downgrade() -> None:
    op.execute(sa.text("UPDATE orders SET status = 'CONFIRMED' WHERE status = 'ACCEPTED'"))
    op.execute(sa.text("UPDATE order_events SET status = 'CONFIRMED' WHERE status = 'ACCEPTED'"))
    _replace_check("orders", "ck_orders_status_valid", OLD_CHECK)
    _replace_check("order_events", "ck_order_events_status_valid", OLD_CHECK)
