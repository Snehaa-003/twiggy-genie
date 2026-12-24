"""Deterministic order lifecycle simulator and transition validator.

Allowed forward path:
    PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED

Allowed cancellation path:
    PLACED -> CANCELLED
    ACCEPTED -> CANCELLED

Terminal states:
    DELIVERED, CANCELLED
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.errors import AppError
from app.db.models import Order, OrderEvent

FORWARD_SEQUENCE: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)

CANCELLABLE_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED"})
TERMINAL_STATUSES: frozenset[str] = frozenset({"DELIVERED", "CANCELLED"})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "PLACED": frozenset({"ACCEPTED", "CANCELLED"}),
    "ACCEPTED": frozenset({"PREPARING", "CANCELLED"}),
    "PREPARING": frozenset({"OUT_FOR_DELIVERY"}),
    "OUT_FOR_DELIVERY": frozenset({"DELIVERED"}),
    "DELIVERED": frozenset(),
    "CANCELLED": frozenset(),
}

STATUS_NOTES: dict[str, str] = {
    "PLACED": "Order placed after explicit user confirmation.",
    "ACCEPTED": "Restaurant accepted the order.",
    "PREPARING": "Kitchen is preparing your dishes.",
    "OUT_FOR_DELIVERY": "Delivery partner picked up your order.",
    "DELIVERED": "Order delivered.",
}


def can_cancel_status(status: str) -> bool:
    """Return True if an order in ``status`` can be cancelled."""
    return status in CANCELLABLE_STATUSES


def validate_transition(current_status: str, target_status: str) -> None:
    """Raise INVALID_STATUS_TRANSITION if ``current_status -> target_status`` is disallowed."""
    allowed = ALLOWED_TRANSITIONS.get(current_status, frozenset())
    if target_status not in allowed:
        raise AppError(
            "INVALID_STATUS_TRANSITION",
            f"Cannot transition order from '{current_status}' to '{target_status}'.",
            status_code=409,
            details={"current_status": current_status, "target_status": target_status},
        )


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _milestone_offsets_seconds(eta_minutes: int) -> list[tuple[str, float]]:
    """Return (status, offset_seconds_from_placed_at) milestones."""
    delivered_seconds = max(15 * 60, int(eta_minutes) * 60)
    return [
        ("ACCEPTED", 60.0),
        ("PREPARING", 180.0),
        ("OUT_FOR_DELIVERY", 720.0),
        ("DELIVERED", float(delivered_seconds)),
    ]


def advance_order_lifecycle(
    session: Session,
    order: Order,
    *,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> list[OrderEvent]:
    """Deterministically advance an order based on elapsed time since ``placed_at``.

    Appends each newly crossed milestone event in sequence and updates
    ``order.status`` (and ``order.delivered_at`` when delivered).
    """
    if order.status in TERMINAL_STATUSES:
        return []

    cfg = settings or get_settings()
    speed = max(1, cfg.lifecycle_speed_multiplier)
    now = _ensure_utc(now_utc or datetime.now(timezone.utc))
    placed_at = _ensure_utc(order.placed_at)
    elapsed_seconds = max(0.0, (now - placed_at).total_seconds()) * speed

    current_idx = FORWARD_SEQUENCE.index(order.status)
    new_events: list[OrderEvent] = []

    for target_status, offset_seconds in _milestone_offsets_seconds(order.eta_minutes):
        target_idx = FORWARD_SEQUENCE.index(target_status)
        if target_idx <= current_idx:
            continue
        if elapsed_seconds < offset_seconds:
            break

        validate_transition(order.status, target_status)
        milestone_time = placed_at + timedelta(seconds=offset_seconds / speed)
        order.status = target_status
        current_idx = target_idx
        if target_status == "DELIVERED":
            order.delivered_at = milestone_time

        event = OrderEvent(
            order_id=order.id,
            status=target_status,
            note=STATUS_NOTES[target_status],
            created_at=milestone_time,
        )
        session.add(event)
        new_events.append(event)

    if new_events:
        order.updated_at = now
        session.add(order)
        session.commit()
        session.refresh(order)

    return new_events
