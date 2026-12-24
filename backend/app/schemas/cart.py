"""Pydantic schemas for shopping cart state and mutations."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.catalog import DishSummary, RestaurantSummary


class AddToCartRequest(BaseModel):
    """Request body for POST /api/cart/items."""

    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(default=1, ge=1, le=50)
    replace_cart: bool = False


class UpdateCartItemRequest(BaseModel):
    """Request body for PATCH /api/cart/items/{item_id}."""

    quantity: int = Field(ge=0, le=50)


class CartItemView(BaseModel):
    """Single line item inside a user's active cart."""

    id: uuid.UUID | None = None
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    prep_minutes: int
    is_safe_for_user: bool
    blocked_reasons: list[str] = Field(default_factory=list)


class CartView(BaseModel):
    """Live server-calculated cart view for the authenticated user."""

    is_empty: bool
    version: int
    restaurant: RestaurantSummary | None = None
    items: list[CartItemView] = Field(default_factory=list)
    subtotal: int = 0
    delivery_fee: int = 0
    simulated_charge: int = 0
    simulated_charge_label: str = "Simulated 5% order charge (not actual GST)"
    total_amount: int = 0
    estimated_eta_minutes: int | None = None
    budget: int | None = None
    exceeds_budget: bool = False
    requires_high_value_ack: bool = False
    high_value_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AddToCartResult(BaseModel):
    """Result of add_to_cart (either added or refused with safe alternatives)."""

    status: Literal["added", "rejected"]
    cart: CartView | None = None
    code: str | None = None
    message: str | None = None
    blocked_reasons: list[str] = Field(default_factory=list)
    safe_alternatives: list[DishSummary] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
