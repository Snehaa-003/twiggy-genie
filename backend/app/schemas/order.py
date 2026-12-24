"""Pydantic schemas for pricing, ETA, order preview, placement, tracking, and cancellation."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.catalog import RestaurantSummary
from app.schemas.profile import AddressView

OrderStatus = Literal[
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
]


class EtaBreakdown(BaseModel):
    """Deterministic ETA calculation details."""

    distance_km: float
    road_distance_km: float
    prep_minutes: int
    travel_minutes: int
    buffer_minutes: int
    eta_minutes: int
    travel_speed_kmh: float = 22.0
    road_multiplier: float = 1.35


class PriceBreakdown(BaseModel):
    """Server-authoritative pricing breakdown (all amounts in whole INR)."""

    subtotal: int
    delivery_fee: int
    simulated_charge: int
    simulated_charge_label: str = "Simulated 5% order charge (not actual GST)"
    total_amount: int


class OrderItemSnapshot(BaseModel):
    """Item snapshot in previews and placed orders."""

    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int


class OrderPreviewResponse(BaseModel):
    """Response returned by preview_order with single-use expiring confirmation ID."""

    confirmation_id: str
    expires_at: datetime
    restaurant: RestaurantSummary
    delivery_address: AddressView
    items: list[OrderItemSnapshot]
    subtotal: int
    delivery_fee: int
    simulated_charge: int
    simulated_charge_label: str = "Simulated 5% order charge (not actual GST)"
    total_amount: int
    eta_minutes: int
    eta_breakdown: EtaBreakdown
    budget: int | None = None
    exceeds_budget: bool
    requires_high_value_ack: bool
    high_value_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    next_step: str


class PlaceOrderResponse(BaseModel):
    """Response returned by place_order upon atomic confirmation consumption."""

    order_id: uuid.UUID
    order_number: str
    status: OrderStatus
    restaurant: RestaurantSummary
    delivery_address: dict[str, object]
    items: list[OrderItemSnapshot]
    subtotal: int
    delivery_fee: int
    simulated_charge: int
    simulated_charge_label: str = "Simulated 5% order charge (not actual GST)"
    total_amount: int
    eta_minutes: int
    placed_at: datetime


class OrderEventView(BaseModel):
    """Single lifecycle transition entry."""

    status: OrderStatus
    note: str | None = None
    created_at: datetime


class OrderTrackingResponse(BaseModel):
    """Full order status and timeline returned by track_order."""

    order_id: uuid.UUID
    order_number: str
    status: OrderStatus
    can_cancel: bool
    restaurant_id: str
    restaurant_name: str
    total_amount: int
    subtotal: int
    delivery_fee: int
    simulated_charge: int
    simulated_charge_label: str = "Simulated 5% order charge (not actual GST)"
    eta_minutes: int
    remaining_minutes: int
    placed_at: datetime
    estimated_delivery_at: datetime
    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None
    cancel_reason: str | None = None
    items: list[OrderItemSnapshot]
    events: list[OrderEventView]


class CancelOrderResponse(BaseModel):
    """Response returned upon successful order cancellation."""

    order_id: uuid.UUID
    order_number: str
    status: Literal["CANCELLED"] = "CANCELLED"
    cancelled_at: datetime
    refund_status: Literal["INITIATED_SIMULATED"] = "INITIATED_SIMULATED"
    reason: str | None = None


class PreviewOrderRequest(BaseModel):
    """Request body for POST /api/orders/preview."""

    address_id: uuid.UUID | None = None
    delivery_instructions: str | None = Field(default=None, max_length=240)


class PlaceOrderRequest(BaseModel):
    """Request body for POST /api/orders/place."""

    confirmation_id: str = Field(min_length=1, max_length=256)
    confirm_high_value: bool = False


class CancelOrderRequest(BaseModel):
    """Optional request body for POST /api/orders/{order_id}/cancel."""

    reason: str | None = Field(default=None, max_length=240)


class OrderListItem(BaseModel):
    """Compact summary row for listing a user's orders."""

    order_id: uuid.UUID
    order_number: str
    status: OrderStatus
    restaurant_id: str
    restaurant_name: str
    total_amount: int
    item_count: int
    eta_minutes: int
    can_cancel: bool
    placed_at: datetime


class OrderListResponse(BaseModel):
    """Paginated list of orders owned by the authenticated user."""

    orders: list[OrderListItem]
    total: int
    limit: int
    offset: int
