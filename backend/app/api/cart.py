"""Authenticated shopping cart REST endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.errors import AppError
from app.db.models import User
from app.db.session import get_db
from app.schemas.cart import (
    AddToCartRequest,
    AddToCartResult,
    CartView,
    UpdateCartItemRequest,
)
from app.services.cart_service import (
    add_to_cart,
    clear_cart,
    remove_cart_item,
    update_cart_item,
    view_cart,
)

router = APIRouter(prefix="/api/cart", tags=["cart"])

_REJECTION_STATUS_MAP = {
    "DISH_NOT_FOUND": 404,
    "RESTAURANT_NOT_FOUND": 404,
    "RESTAURANT_CLOSED": 409,
    "DIFFERENT_RESTAURANT": 409,
    "ALLERGEN_CONFLICT": 400,
    "DIET_VIOLATION": 400,
    "INVALID_QUANTITY": 400,
}


@router.get("", response_model=CartView)
def get_cart(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartView:
    """Return the authenticated user's cart with live pricing and warnings."""
    return view_cart(db, user)


@router.post("/items", response_model=AddToCartResult, status_code=status.HTTP_201_CREATED)
def post_cart_item(
    payload: AddToCartRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AddToCartResult:
    """Add a dish to the authenticated user's cart, enforcing all safety guardrails."""
    result = add_to_cart(
        db,
        user,
        dish_id=payload.dish_id,
        quantity=payload.quantity,
        replace_cart=payload.replace_cart,
    )
    if result.status == "rejected":
        code = result.code or "CART_ITEM_REJECTED"
        http_status = _REJECTION_STATUS_MAP.get(code, 400)
        raise AppError(
            code,
            result.message or "Dish could not be added to cart.",
            status_code=http_status,
            details={
                "blocked_reasons": result.blocked_reasons,
                "safe_alternatives": [alt.model_dump() for alt in result.safe_alternatives],
            },
        )
    return result


@router.patch("/items/{item_id}", response_model=CartView)
def patch_cart_item(
    item_id: str,
    payload: UpdateCartItemRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartView:
    """Update quantity for an item (accepts CartItem UUID or dish_id; 0 removes)."""
    return update_cart_item(db, user, item_id, payload.quantity)


@router.delete("/items/{item_id}", response_model=CartView)
def delete_cart_item(
    item_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartView:
    """Remove an item (accepts CartItem UUID or dish_id) from the user's cart."""
    return remove_cart_item(db, user, item_id)


@router.delete("", response_model=CartView)
def empty_cart(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartView:
    """Clear all items from the authenticated user's cart."""
    return clear_cart(db, user)
