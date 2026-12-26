"""Shopping cart service with strict user ownership and safety guardrails.

Enforces:
- One active cart per authenticated user (single restaurant per cart).
- Quantity bounds (1..50 per dish).
- Closed-restaurant and open-hours rejection.
- Hard diet and allergen refusal with safe alternatives.
- Live server-authoritative pricing and cart version bumping on every mutation.
"""

from __future__ import annotations

from datetime import datetime
import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.cities import get_city_centroid
from app.core.errors import AppError
from app.db.models import Cart, CartItem, Dish, Restaurant, User
from app.schemas.cart import AddToCartResult, CartItemView, CartView
from app.services.catalog_service import build_restaurant_summary, find_safe_alternatives
from app.services.eta import (
    SIMULATED_CHARGE_LABEL,
    calculate_eta_breakdown,
    calculate_price_breakdown,
)
from app.services.guardrails import (
    check_restaurant_open,
    evaluate_dish_safety,
    requires_high_value_acknowledgement,
)
from app.services.user_service import get_default_address

MAX_ITEM_QUANTITY = 50


def get_or_create_cart(session: Session, user: User, *, for_update: bool = False) -> Cart:
    """Return the authenticated user's cart, creating an empty row if absent."""
    stmt = select(Cart).where(Cart.user_id == user.id)
    if for_update:
        stmt = stmt.with_for_update()
    cart = session.scalar(stmt)
    if cart is None:
        cart = Cart(user_id=user.id, restaurant_id=None, version=1)
        session.add(cart)
        session.flush()
    return cart


def _get_delivery_coords(session: Session, user: User, restaurant: Restaurant) -> tuple[float, float]:
    addr = get_default_address(session, user.id)
    if addr is not None:
        return addr.lat, addr.lng
    return get_city_centroid(restaurant.city)


def view_cart(
    session: Session,
    user: User,
    *,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> CartView:
    """Build live server-calculated CartView strictly for the authenticated user."""
    cart = session.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is None or not cart.restaurant_id:
        return CartView(
            is_empty=True,
            version=cart.version if cart else 1,
            budget=user.budget,
            simulated_charge_label=SIMULATED_CHARGE_LABEL,
        )

    rows = session.execute(
        select(CartItem, Dish)
        .join(Dish, CartItem.dish_id == Dish.id)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.added_at.asc(), CartItem.id.asc())
    ).all()

    if not rows:
        return CartView(
            is_empty=True,
            version=cart.version,
            budget=user.budget,
            simulated_charge_label=SIMULATED_CHARGE_LABEL,
        )

    restaurant = session.get(Restaurant, cart.restaurant_id)
    if restaurant is None:
        return CartView(
            is_empty=True,
            version=cart.version,
            budget=user.budget,
            simulated_charge_label=SIMULATED_CHARGE_LABEL,
        )

    item_views: list[CartItemView] = []
    warnings: list[str] = []
    subtotal = 0
    max_prep = 1

    can_order, closed_reason = check_restaurant_open(
        restaurant,
        enforce_clock=enforce_clock,
        now_utc=now_utc,
        settings=settings,
    )
    if not can_order and closed_reason:
        warnings.append(closed_reason)

    for cart_item, dish in rows:
        line_total = dish.price * cart_item.quantity
        subtotal += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        is_safe, blocked_reasons = evaluate_dish_safety(dish, user)
        if not is_safe:
            warnings.append(
                f"'{dish.name}' ({dish.id}) conflicts with your profile: {', '.join(blocked_reasons)}."
            )
        item_views.append(
            CartItemView(
                id=cart_item.id,
                dish_id=dish.id,
                name=dish.name,
                quantity=cart_item.quantity,
                unit_price=dish.price,
                line_total=line_total,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens or []),
                prep_minutes=dish.prep_minutes,
                is_safe_for_user=is_safe,
                blocked_reasons=blocked_reasons,
            )
        )

    addr_lat, addr_lng = _get_delivery_coords(session, user, restaurant)
    eta = calculate_eta_breakdown(
        rest_lat=restaurant.lat,
        rest_lng=restaurant.lng,
        addr_lat=addr_lat,
        addr_lng=addr_lng,
        prep_minutes=max_prep,
    )
    pricing = calculate_price_breakdown(subtotal, eta.distance_km, settings=settings)
    req_ack, exceeds_budget, hv_reasons = requires_high_value_acknowledgement(
        pricing.total_amount, user, settings=settings
    )
    warnings.extend(hv_reasons)

    return CartView(
        is_empty=False,
        version=cart.version,
        restaurant=build_restaurant_summary(
            restaurant,
            travel_minutes=eta.travel_minutes,
            enforce_clock=enforce_clock,
            now_utc=now_utc,
            settings=settings,
        ),
        items=item_views,
        subtotal=pricing.subtotal,
        delivery_fee=pricing.delivery_fee,
        simulated_charge=pricing.simulated_charge,
        simulated_charge_label=pricing.simulated_charge_label,
        total_amount=pricing.total_amount,
        estimated_eta_minutes=eta.eta_minutes,
        budget=user.budget,
        exceeds_budget=exceeds_budget,
        requires_high_value_ack=req_ack,
        high_value_reasons=hv_reasons,
        warnings=warnings,
    )


def add_to_cart(
    session: Session,
    user: User,
    dish_id: str,
    quantity: int = 1,
    *,
    replace_cart: bool = False,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> AddToCartResult:
    """Validate and add a dish to the user's cart; refuse unsafe items with alternatives."""
    if quantity < 1 or quantity > MAX_ITEM_QUANTITY:
        return AddToCartResult(
            status="rejected",
            code="INVALID_QUANTITY",
            message=f"Quantity must be between 1 and {MAX_ITEM_QUANTITY}.",
        )

    dish = session.get(Dish, dish_id.strip().upper())
    if dish is None:
        return AddToCartResult(
            status="rejected",
            code="DISH_NOT_FOUND",
            message=f"Dish '{dish_id}' was not found.",
        )

    restaurant = session.get(Restaurant, dish.restaurant_id)
    if restaurant is None:
        return AddToCartResult(
            status="rejected",
            code="RESTAURANT_NOT_FOUND",
            message=f"Restaurant for dish '{dish.id}' was not found.",
        )

    # 1. Closed restaurant / opening-hours guardrail.
    can_order, closed_reason = check_restaurant_open(
        restaurant,
        enforce_clock=enforce_clock,
        now_utc=now_utc,
        settings=settings,
    )
    if not can_order:
        alternatives = find_safe_alternatives(
            session,
            user,
            city=restaurant.city,
            exclude_dish_id=dish.id,
            enforce_clock=enforce_clock,
            now_utc=now_utc,
            settings=settings,
        )
        return AddToCartResult(
            status="rejected",
            code="RESTAURANT_CLOSED",
            message=closed_reason or f"{restaurant.name} is currently closed.",
            blocked_reasons=["restaurant_closed"],
            safe_alternatives=alternatives,
        )

    # 2. Diet & allergen hard guardrail.
    is_safe, blocked_reasons = evaluate_dish_safety(dish, user)
    if not is_safe:
        has_allergen = any(r.startswith("allergen_conflict:") for r in blocked_reasons)
        code = "ALLERGEN_CONFLICT" if has_allergen else "DIET_VIOLATION"
        alternatives = find_safe_alternatives(
            session,
            user,
            restaurant_id=restaurant.id,
            city=restaurant.city,
            exclude_dish_id=dish.id,
            enforce_clock=enforce_clock,
            now_utc=now_utc,
            settings=settings,
        )
        return AddToCartResult(
            status="rejected",
            code=code,
            message=f"Cannot add '{dish.name}' ({dish.id}): conflicts with your profile ({', '.join(blocked_reasons)}).",
            blocked_reasons=blocked_reasons,
            safe_alternatives=alternatives,
        )

    cart = get_or_create_cart(session, user, for_update=True)

    # 3. Single-restaurant cart enforcement.
    if cart.restaurant_id is not None and cart.restaurant_id != restaurant.id:
        if not replace_cart:
            current_rest = session.get(Restaurant, cart.restaurant_id)
            current_name = current_rest.name if current_rest else cart.restaurant_id
            return AddToCartResult(
                status="rejected",
                code="DIFFERENT_RESTAURANT",
                message=(
                    f"Your cart already has items from {current_name} ({cart.restaurant_id}). "
                    f"Clear your cart or pass replace_cart=true to switch to {restaurant.name} ({restaurant.id})."
                ),
                blocked_reasons=["different_restaurant"],
            )
        session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = restaurant.id

    if cart.restaurant_id is None:
        cart.restaurant_id = restaurant.id

    existing_item = session.scalar(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish.id)
    )
    if existing_item is not None:
        new_qty = existing_item.quantity + quantity
        if new_qty > MAX_ITEM_QUANTITY:
            return AddToCartResult(
                status="rejected",
                code="INVALID_QUANTITY",
                message=f"Total quantity for '{dish.name}' cannot exceed {MAX_ITEM_QUANTITY}.",
            )
        existing_item.quantity = new_qty
    else:
        session.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=quantity))

    cart.version += 1
    session.add(cart)
    session.commit()

    cart_view = view_cart(
        session,
        user,
        enforce_clock=enforce_clock,
        now_utc=now_utc,
        settings=settings,
    )
    return AddToCartResult(
        status="added",
        cart=cart_view,
        warnings=list(cart_view.warnings),
    )


def update_cart_item(
    session: Session,
    user: User,
    dish_id: str,
    quantity: int,
    *,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> CartView:
    """Update item quantity (0 removes it), validating safety and incrementing cart version."""
    if quantity < 0 or quantity > MAX_ITEM_QUANTITY:
        raise AppError(
            "INVALID_QUANTITY",
            f"Quantity must be between 0 and {MAX_ITEM_QUANTITY}.",
            status_code=400,
        )

    cart = session.scalar(select(Cart).where(Cart.user_id == user.id).with_for_update())
    if cart is None:
        raise AppError("CART_ITEM_NOT_FOUND", "Item not found in cart.", status_code=404)

    # Support either CartItem UUID or dish_id (e.g., "D0001"), scoped strictly to this user's cart.
    item: CartItem | None = None
    raw_ref = dish_id.strip()
    try:
        item_uuid = uuid.UUID(raw_ref)
        item = session.scalar(
            select(CartItem).where(CartItem.cart_id == cart.id, CartItem.id == item_uuid)
        )
    except ValueError:
        item = session.scalar(
            select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == raw_ref.upper())
        )
    if item is None:
        raise AppError("CART_ITEM_NOT_FOUND", "Item not found in cart.", status_code=404)

    normalized_dish_id = item.dish_id

    if quantity == 0:
        session.delete(item)
        session.flush()
        remaining = session.scalar(
            select(CartItem.id).where(CartItem.cart_id == cart.id).limit(1)
        )
        if remaining is None:
            cart.restaurant_id = None
    else:
        dish = session.get(Dish, normalized_dish_id)
        if dish is None:
            raise AppError("DISH_NOT_FOUND", f"Dish '{dish_id}' was not found.", status_code=404)
        restaurant = session.get(Restaurant, dish.restaurant_id)
        if restaurant is not None:
            can_order, closed_reason = check_restaurant_open(
                restaurant,
                enforce_clock=enforce_clock,
                now_utc=now_utc,
                settings=settings,
            )
            if not can_order:
                raise AppError(
                    "RESTAURANT_CLOSED",
                    closed_reason or "Restaurant is closed.",
                    status_code=409,
                )
        is_safe, blocked_reasons = evaluate_dish_safety(dish, user)
        if not is_safe:
            has_allergen = any(r.startswith("allergen_conflict:") for r in blocked_reasons)
            raise AppError(
                "ALLERGEN_CONFLICT" if has_allergen else "DIET_VIOLATION",
                f"Cannot update '{dish.name}': conflicts with your profile ({', '.join(blocked_reasons)}).",
                status_code=400,
                details={"blocked_reasons": blocked_reasons},
            )
        item.quantity = quantity
        session.add(item)

    cart.version += 1
    session.add(cart)
    session.commit()

    return view_cart(
        session,
        user,
        enforce_clock=enforce_clock,
        now_utc=now_utc,
        settings=settings,
    )


def remove_cart_item(
    session: Session,
    user: User,
    dish_id: str,
    *,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> CartView:
    """Remove a dish from the authenticated user's cart."""
    return update_cart_item(
        session,
        user,
        dish_id,
        0,
        enforce_clock=enforce_clock,
        now_utc=now_utc,
        settings=settings,
    )


def clear_cart(session: Session, user: User) -> CartView:
    """Remove all items from the authenticated user's cart and bump version."""
    cart = session.scalar(select(Cart).where(Cart.user_id == user.id).with_for_update())
    if cart is not None:
        session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        cart.version += 1
        session.add(cart)
        session.commit()
    return view_cart(session, user)
