"""Authenticated order preview, placement, listing, tracking, and cancellation endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.models import User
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
from app.services.order_service import (
    cancel_order,
    count_orders,
    list_orders,
    place_order,
    preview_order,
    track_order,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])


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
