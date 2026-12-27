"""Authenticated order preview, placement, listing, tracking, live SSE, and cancellation endpoints."""

from __future__ import annotations

import asyncio
import json
import time
import uuid

from fastapi import APIRouter, Body, Depends, Header, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.config import Settings, get_settings
from app.db.models import Order, OrderEvent, User
from app.db.session import get_db
from app.schemas.order import (
    CancelOrderRequest,
    CancelOrderResponse,
    OrderListResponse,
    OrderPreviewResponse,
    OrderTrackingResponse,
    PlaceOrderRequest,
    PlaceOrderResponse,
    PreviewOrderRequest,
)
from app.services.lifecycle import TERMINAL_STATUSES, advance_order_lifecycle
from app.services.order_service import (
    _get_owned_order,
    cancel_order,
    count_orders,
    list_orders,
    place_order,
    preview_order,
    track_order,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])

# Poll cadence for live order SSE (module constants for clean deterministic test overrides).
_ORDER_STREAM_POLL_SECONDS = 2.0
_ORDER_STREAM_MAX_SECONDS = 3600.0
_ORDER_STREAM_KEEPALIVE_EVERY = 7  # ~14s at 2s poll interval


@router.post("/preview", response_model=OrderPreviewResponse, status_code=status.HTTP_201_CREATED)
def post_order_preview(
    payload: PreviewOrderRequest = Body(default_factory=PreviewOrderRequest),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderPreviewResponse:
    """Validate cart and issue a user-bound, expiring confirmation ID (never places order)."""
    return preview_order(
        db,
        user,
        address_id=payload.address_id,
        delivery_instructions=payload.delivery_instructions,
    )


@router.post("/place", response_model=PlaceOrderResponse, status_code=status.HTTP_201_CREATED)
def post_place_order(
    payload: PlaceOrderRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PlaceOrderResponse:
    """Atomically validate and consume confirmation_id to place an order."""
    return place_order(
        db,
        user,
        confirmation_id=payload.confirmation_id,
        confirm_high_value=payload.confirm_high_value,
    )


@router.get("", response_model=OrderListResponse)
def get_orders(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderListResponse:
    """List paginated orders owned strictly by the authenticated user."""
    items = list_orders(db, user, limit=limit, offset=offset)
    total = count_orders(db, user)
    return OrderListResponse(orders=items, total=total, limit=limit, offset=offset)


@router.get("/{order_id}", response_model=OrderTrackingResponse)
def get_order_detail(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderTrackingResponse:
    """Return full order details, items, pricing, and lifecycle events for an owned order."""
    return track_order(db, user, order_id)


@router.get("/{order_id}/track", response_model=OrderTrackingResponse)
def get_order_tracking(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderTrackingResponse:
    """Advance deterministic lifecycle and return live tracking status and timeline."""
    return track_order(db, user, order_id)


@router.post("/{order_id}/cancel", response_model=CancelOrderResponse)
def post_cancel_order(
    order_id: str,
    payload: CancelOrderRequest | None = Body(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CancelOrderResponse:
    """Cancel an owned order if it is still in PLACED or ACCEPTED status."""
    return cancel_order(db, user, order_id, reason=payload.reason if payload else None)


def _format_order_sse(event: OrderEvent, order: Order) -> str:
    payload = {
        "event_id": str(event.id),
        "order_id": str(order.id),
        "order_number": order.order_number,
        "status": event.status,
        "note": event.note,
        "created_at": event.created_at.isoformat(),
        "is_terminal": event.status in TERMINAL_STATUSES,
    }
    return f"id: {event.id}\nevent: order_status\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _parse_after_event_id(raw_value: str | None) -> uuid.UUID | None:
    if not raw_value:
        return None
    try:
        return uuid.UUID(raw_value.strip())
    except ValueError:
        return None


def _open_poll_session(request: Request):
    """Open a fresh short-lived DB session per poll, honoring FastAPI dependency overrides."""
    db_dep = request.app.dependency_overrides.get(get_db, get_db)
    return db_dep()


@router.get("/{order_id}/events/stream")
async def stream_order_events(
    order_id: str,
    request: Request,
    after_event_id: str | None = Query(default=None),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    """Stream real order lifecycle events via SSE for an authenticated owner (G3).

    Supports reconnect & missed-event recovery via ``Last-Event-ID`` header or
    ``after_event_id`` query parameter without emitting duplicate events.
    """
    # Verify strict ownership BEFORE opening the SSE stream (404 if missing or foreign).
    initial_order = _get_owned_order(db, user, order_id)
    owned_order_uuid = initial_order.id
    owned_user_uuid = user.id
    cursor_uuid = _parse_after_event_id(last_event_id or after_event_id)

    async def event_generator():
        sent_ids: set[uuid.UUID] = set()
        cursor_active = cursor_uuid
        started = time.monotonic()
        idle_polls = 0

        while True:
            if await request.is_disconnected():
                break

            emitted_this_poll = False
            session_gen = _open_poll_session(request)
            poll_db: Session = next(session_gen)
            try:
                order = poll_db.scalar(
                    select(Order).where(
                        Order.id == owned_order_uuid,
                        Order.user_id == owned_user_uuid,
                    )
                )
                if order is None:
                    yield (
                        "event: stream_end\n"
                        f"data: {json.dumps({'order_id': str(owned_order_uuid), 'reason': 'not_found'})}\n\n"
                    )
                    break

                # Advance deterministic lifecycle using the real simulator (no fabricated events).
                advance_order_lifecycle(poll_db, order, settings=settings)

                raw_events = list(
                    poll_db.scalars(
                        select(OrderEvent)
                        .where(OrderEvent.order_id == owned_order_uuid)
                        .order_by(OrderEvent.created_at.asc(), OrderEvent.id.asc())
                    ).all()
                )
                # Ensure deterministic lifecycle order even under clock skew.
                status_rank = {
                    "PLACED": 0,
                    "ACCEPTED": 1,
                    "PREPARING": 2,
                    "OUT_FOR_DELIVERY": 3,
                    "DELIVERED": 4,
                    "CANCELLED": 5,
                }
                events = sorted(
                    raw_events,
                    key=lambda ev: (status_rank.get(ev.status, 99), ev.created_at, str(ev.id)),
                )

                # Skip events up to & including the client's reconnect cursor (only if owned by this order).
                start_idx = 0
                if cursor_active is not None:
                    for idx, ev in enumerate(events):
                        if ev.id == cursor_active:
                            start_idx = idx + 1
                            break
                    # Only apply cursor once on connect so future new events flow cleanly.
                    for ev in events[:start_idx]:
                        sent_ids.add(ev.id)
                    cursor_active = None

                for ev in events[start_idx:]:
                    if ev.id in sent_ids:
                        continue
                    sent_ids.add(ev.id)
                    emitted_this_poll = True
                    yield _format_order_sse(ev, order)

                is_terminal = order.status in TERMINAL_STATUSES
                current_status = order.status
            finally:
                try:
                    next(session_gen)
                except StopIteration:
                    pass

            if is_terminal:
                end_payload = {
                    "order_id": str(owned_order_uuid),
                    "status": current_status,
                    "reason": "terminal_status",
                }
                yield f"event: stream_end\ndata: {json.dumps(end_payload)}\n\n"
                break

            if (time.monotonic() - started) >= _ORDER_STREAM_MAX_SECONDS:
                end_payload = {
                    "order_id": str(owned_order_uuid),
                    "status": current_status,
                    "reason": "timeout",
                }
                yield f"event: stream_end\ndata: {json.dumps(end_payload)}\n\n"
                break

            if emitted_this_poll:
                idle_polls = 0
            else:
                idle_polls += 1
                if idle_polls >= _ORDER_STREAM_KEEPALIVE_EVERY:
                    idle_polls = 0
                    yield ": keepalive\n\n"

            await asyncio.sleep(_ORDER_STREAM_POLL_SECONDS)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
