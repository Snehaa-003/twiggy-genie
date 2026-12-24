"""Order preview, atomic placement, tracking, and cancellation services.

Security guarantees:
- preview_order mints a 256-bit CSPRNG confirmation ID and stores ONLY its SHA-256 hash.
- Previews expire after 10 minutes and bind to user_id, address_id, cart_version,
  cart_hash (canonical dish_id/qty/unit_price), and total_amount.
- place_order runs inside a single DB transaction with row locking (FOR UPDATE on
  PostgreSQL) plus UNIQUE(preview_id) to guarantee one-time use and prevent races.
- place_order re-checks restaurant open status, diet, allergens, address ownership,
  authoritative pricing, and high-value/budget acknowledgement (> ₹2,000 OR > budget).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.errors import AppError
from app.db.models import (
    Cart,
    CartItem,
    Dish,
    Order,
    OrderEvent,
    OrderItem,
    OrderPreview,
    Restaurant,
    User,
    UserAddress,
)
from app.schemas.order import (
    CancelOrderResponse,
    OrderEventView,
    OrderItemSnapshot,
    OrderListItem,
    OrderPreviewResponse,
    OrderTrackingResponse,
    PlaceOrderResponse,
)
from app.schemas.profile import AddressView
from app.services.catalog_service import build_restaurant_summary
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
from app.services.lifecycle import (
    advance_order_lifecycle,
    can_cancel_status,
    validate_transition,
)
from app.services.user_service import get_default_address

MAX_INSTRUCTION_LENGTH = 240


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _hash_confirmation_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def compute_cart_hash(items: list[tuple[str, int, int]]) -> str:
    """Compute canonical SHA-256 digest of ``[(dish_id, quantity, unit_price), ...]``."""
    canonical = sorted(
        [{"dish_id": d_id, "quantity": qty, "unit_price": price} for d_id, qty, price in items],
        key=lambda row: row["dish_id"],
    )
    encoded = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _resolve_user_address(
    session: Session,
    user: User,
    address_id: uuid.UUID | None,
) -> UserAddress:
    """Resolve explicit or default delivery address owned strictly by ``user``."""
    if address_id is not None:
        addr = session.scalar(
            select(UserAddress).where(
                UserAddress.id == address_id,
                UserAddress.user_id == user.id,
            )
        )
        if addr is None:
            raise AppError(
                "ADDRESS_NOT_FOUND",
                "Delivery address not found for your account.",
                status_code=404,
            )
        return addr

    default_addr = get_default_address(session, user.id)
    if default_addr is None:
        raise AppError(
            "NO_ADDRESS",
            "Please add a delivery address before previewing an order.",
            status_code=400,
        )
    return default_addr


def _load_cart_and_items(
    session: Session,
    user: User,
    *,
    for_update: bool = False,
) -> tuple[Cart, Restaurant, list[tuple[CartItem, Dish]]]:
    stmt = select(Cart).where(Cart.user_id == user.id)
    if for_update:
        stmt = stmt.with_for_update()
    cart = session.scalar(stmt)
    if cart is None or not cart.restaurant_id:
        raise AppError("EMPTY_CART", "Your cart is empty.", status_code=400)

    rows = list(
        session.execute(
            select(CartItem, Dish)
            .join(Dish, CartItem.dish_id == Dish.id)
            .where(CartItem.cart_id == cart.id)
            .order_by(CartItem.added_at.asc(), CartItem.id.asc())
        ).all()
    )
    if not rows:
        raise AppError("EMPTY_CART", "Your cart is empty.", status_code=400)

    restaurant = session.get(Restaurant, cart.restaurant_id)
    if restaurant is None:
        raise AppError("RESTAURANT_NOT_FOUND", "Cart restaurant no longer exists.", status_code=404)

    return cart, restaurant, rows


def _validate_items_safe(
    user: User,
    restaurant: Restaurant,
    rows: list[tuple[CartItem, Dish]],
    *,
    enforce_clock: bool | None,
    now_utc: datetime,
    settings: Settings,
) -> None:
    can_order, closed_reason = check_restaurant_open(
        restaurant,
        enforce_clock=enforce_clock,
        now_utc=now_utc,
        settings=settings,
    )
    if not can_order:
        raise AppError(
            "RESTAURANT_CLOSED",
            closed_reason or f"{restaurant.name} is currently closed.",
            status_code=409,
        )

    for _cart_item, dish in rows:
        is_safe, blocked_reasons = evaluate_dish_safety(dish, user)
        if not is_safe:
            has_allergen = any(r.startswith("allergen_conflict:") for r in blocked_reasons)
            raise AppError(
                "ALLERGEN_CONFLICT" if has_allergen else "DIET_VIOLATION",
                f"Dish '{dish.name}' ({dish.id}) conflicts with your profile ({', '.join(blocked_reasons)}).",
                status_code=400,
                details={"dish_id": dish.id, "blocked_reasons": blocked_reasons},
            )


def _generate_order_number(now: datetime) -> str:
    return f"TWG-{now.strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"


def preview_order(
    session: Session,
    user: User,
    *,
    address_id: uuid.UUID | None = None,
    delivery_instructions: str | None = None,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> OrderPreviewResponse:
    """Validate cart, compute authoritative totals/ETA, and issue expiring confirmation ID."""
    cfg = settings or get_settings()
    now = _ensure_utc(now_utc or datetime.now(timezone.utc))

    cart, restaurant, rows = _load_cart_and_items(session, user)
    _validate_items_safe(
        user,
        restaurant,
        rows,
        enforce_clock=enforce_clock,
        now_utc=now,
        settings=cfg,
    )
    address = _resolve_user_address(session, user, address_id)

    item_snapshots: list[OrderItemSnapshot] = []
    hash_tuples: list[tuple[str, int, int]] = []
    subtotal = 0
    max_prep = 1

    for cart_item, dish in rows:
        line_total = dish.price * cart_item.quantity
        subtotal += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        hash_tuples.append((dish.id, cart_item.quantity, dish.price))
        item_snapshots.append(
            OrderItemSnapshot(
                dish_id=dish.id,
                name=dish.name,
                quantity=cart_item.quantity,
                unit_price=dish.price,
                line_total=line_total,
            )
        )

    eta = calculate_eta_breakdown(
        rest_lat=restaurant.lat,
        rest_lng=restaurant.lng,
        addr_lat=address.lat,
        addr_lng=address.lng,
        prep_minutes=max_prep,
    )
    pricing = calculate_price_breakdown(subtotal, eta.distance_km, settings=cfg)
    requires_ack, exceeds_budget, hv_reasons = requires_high_value_acknowledgement(
        pricing.total_amount, user, settings=cfg
    )

    cleaned_instructions: str | None = None
    if delivery_instructions is not None:
        cleaned_instructions = delivery_instructions.strip()[:MAX_INSTRUCTION_LENGTH] or None

    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_confirmation_token(raw_token)
    cart_hash = compute_cart_hash(hash_tuples)
    expires_at = now + timedelta(minutes=cfg.confirmation_ttl_minutes)

    address_view = AddressView.model_validate(address)
    snapshot = {
        "restaurant_id": restaurant.id,
        "restaurant_name": restaurant.name,
        "items": [item.model_dump() for item in item_snapshots],
        "address": address_view.model_dump(mode="json"),
        "eta": eta.model_dump(),
        "pricing": pricing.model_dump(),
        "delivery_instructions": cleaned_instructions,
    }

    preview = OrderPreview(
        token_hash=token_hash,
        user_id=user.id,
        restaurant_id=restaurant.id,
        address_id=address.id,
        cart_version=cart.version,
        cart_hash=cart_hash,
        snapshot_json=snapshot,
        subtotal=pricing.subtotal,
        delivery_fee=pricing.delivery_fee,
        simulated_charge=pricing.simulated_charge,
        total_amount=pricing.total_amount,
        eta_minutes=eta.eta_minutes,
        requires_high_value_ack=requires_ack,
        expires_at=expires_at,
        used_at=None,
        created_at=now,
    )
    session.add(preview)
    session.commit()

    next_step = (
        f"Total is ₹{pricing.total_amount} (confirmation required). "
        "Please explicitly confirm this order and acknowledge the high-value/budget warning before placing it."
        if requires_ack
        else f"Total is ₹{pricing.total_amount}. Ask the user to explicitly confirm before calling place_order."
    )

    return OrderPreviewResponse(
        confirmation_id=raw_token,
        expires_at=expires_at,
        restaurant=build_restaurant_summary(
            restaurant,
            travel_minutes=eta.travel_minutes,
            enforce_clock=enforce_clock,
            now_utc=now,
            settings=cfg,
        ),
        delivery_address=address_view,
        items=item_snapshots,
        subtotal=pricing.subtotal,
        delivery_fee=pricing.delivery_fee,
        simulated_charge=pricing.simulated_charge,
        simulated_charge_label=pricing.simulated_charge_label,
        total_amount=pricing.total_amount,
        eta_minutes=eta.eta_minutes,
        eta_breakdown=eta,
        budget=user.budget,
        exceeds_budget=exceeds_budget,
        requires_high_value_ack=requires_ack,
        high_value_reasons=hv_reasons,
        warnings=hv_reasons,
        next_step=next_step,
    )


def place_order(
    session: Session,
    user: User,
    confirmation_id: str,
    *,
    confirm_high_value: bool = False,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> PlaceOrderResponse:
    """Atomically validate and consume ``confirmation_id`` to create a single order."""
    if not confirmation_id or not confirmation_id.strip():
        raise AppError(
            "INVALID_CONFIRMATION",
            "A valid confirmation_id from preview_order is required.",
            status_code=400,
        )

    cfg = settings or get_settings()
    now = _ensure_utc(now_utc or datetime.now(timezone.utc))
    token_hash = _hash_confirmation_token(confirmation_id.strip())

    # 1. Row-level lock on order_previews (PostgreSQL FOR UPDATE; SQLite serializes writes).
    preview = session.scalar(
        select(OrderPreview).where(OrderPreview.token_hash == token_hash).with_for_update()
    )
    if preview is None or preview.user_id != user.id:
        raise AppError(
            "INVALID_CONFIRMATION",
            "Confirmation ID is invalid.",
            status_code=400,
        )

    if preview.used_at is not None:
        raise AppError(
            "CONFIRMATION_ALREADY_USED",
            "This confirmation ID has already been used.",
            status_code=409,
        )

    if _ensure_utc(preview.expires_at) <= now:
        raise AppError(
            "CONFIRMATION_EXPIRED",
            "This confirmation ID has expired. Please call preview_order again.",
            status_code=409,
        )

    # 2. Verify live cart state still matches preview snapshot & version.
    cart, restaurant, rows = _load_cart_and_items(session, user, for_update=True)
    if restaurant.id != preview.restaurant_id or cart.version != preview.cart_version:
        raise AppError(
            "CART_CHANGED_SINCE_PREVIEW",
            "Your cart changed after preview_order. Please preview again before placing the order.",
            status_code=409,
        )

    current_hash_tuples = [(dish.id, cart_item.quantity, dish.price) for cart_item, dish in rows]
    if compute_cart_hash(current_hash_tuples) != preview.cart_hash:
        raise AppError(
            "CART_CHANGED_SINCE_PREVIEW",
            "Cart items or prices changed after preview_order. Please preview again.",
            status_code=409,
        )

    # 3. Verify delivery address still belongs to this user.
    address = _resolve_user_address(session, user, preview.address_id)

    # 4. Re-check restaurant availability and user diet/allergen profile right before committing.
    _validate_items_safe(
        user,
        restaurant,
        rows,
        enforce_clock=enforce_clock,
        now_utc=now,
        settings=cfg,
    )

    # 5. Recompute authoritative pricing & ETA.
    subtotal = sum(dish.price * cart_item.quantity for cart_item, dish in rows)
    max_prep = max(dish.prep_minutes for _ci, dish in rows)
    eta = calculate_eta_breakdown(
        rest_lat=restaurant.lat,
        rest_lng=restaurant.lng,
        addr_lat=address.lat,
        addr_lng=address.lng,
        prep_minutes=max_prep,
    )
    pricing = calculate_price_breakdown(subtotal, eta.distance_km, settings=cfg)
    if pricing.total_amount != preview.total_amount:
        raise AppError(
            "PRICE_CHANGED_SINCE_PREVIEW",
            "Order pricing changed since preview. Please run preview_order again.",
            status_code=409,
        )

    # 6. High-value / budget explicit acknowledgement gate.
    req_ack, _exceeds_budget, hv_reasons = requires_high_value_acknowledgement(
        pricing.total_amount, user, settings=cfg
    )
    if (preview.requires_high_value_ack or req_ack) and not confirm_high_value:
        raise AppError(
            "HIGH_VALUE_ACK_REQUIRED",
            "Explicit high-value/budget acknowledgement (confirm_high_value=true) is required before placing this order.",
            status_code=409,
            details={"total_amount": pricing.total_amount, "reasons": hv_reasons},
        )

    # 7. Atomically mark preview used, create order + items + initial event, and clear cart.
    address_snapshot = AddressView.model_validate(address).model_dump(mode="json")
    delivery_instructions = preview.snapshot_json.get("delivery_instructions")

    preview.used_at = now
    order = Order(
        order_number=_generate_order_number(now),
        user_id=user.id,
        restaurant_id=restaurant.id,
        address_id=address.id,
        delivery_address_snapshot=address_snapshot,
        preview_id=preview.id,
        status="PLACED",
        subtotal=pricing.subtotal,
        delivery_fee=pricing.delivery_fee,
        simulated_charge=pricing.simulated_charge,
        total_amount=pricing.total_amount,
        eta_minutes=eta.eta_minutes,
        delivery_instructions=delivery_instructions,
        placed_at=now,
        updated_at=now,
    )
    session.add(preview)
    session.add(order)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "CONFIRMATION_ALREADY_USED",
            "This confirmation ID has already been used.",
            status_code=409,
        ) from exc

    item_snapshots: list[OrderItemSnapshot] = []
    for cart_item, dish in rows:
        line_total = dish.price * cart_item.quantity
        session.add(
            OrderItem(
                order_id=order.id,
                dish_id=dish.id,
                dish_name_snapshot=dish.name,
                unit_price=dish.price,
                quantity=cart_item.quantity,
                line_total=line_total,
            )
        )
        item_snapshots.append(
            OrderItemSnapshot(
                dish_id=dish.id,
                name=dish.name,
                quantity=cart_item.quantity,
                unit_price=dish.price,
                line_total=line_total,
            )
        )

    session.add(
        OrderEvent(
            order_id=order.id,
            status="PLACED",
            note="Order placed after explicit user confirmation.",
            created_at=now,
        )
    )

    session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    cart.version += 1
    session.add(cart)
    session.commit()

    return PlaceOrderResponse(
        order_id=order.id,
        order_number=order.order_number,
        status=order.status,
        restaurant=build_restaurant_summary(
            restaurant,
            travel_minutes=eta.travel_minutes,
            enforce_clock=enforce_clock,
            now_utc=now,
            settings=cfg,
        ),
        delivery_address=address_snapshot,
        items=item_snapshots,
        subtotal=order.subtotal,
        delivery_fee=order.delivery_fee,
        simulated_charge=order.simulated_charge,
        simulated_charge_label=SIMULATED_CHARGE_LABEL,
        total_amount=order.total_amount,
        eta_minutes=order.eta_minutes,
        placed_at=_ensure_utc(order.placed_at),
    )


def _get_owned_order(session: Session, user: User, order_ref: str) -> Order:
    """Locate an order by UUID or order_number, strictly scoped to ``user.id``."""
    ref = order_ref.strip()
    order: Order | None = None
    try:
        order_uuid = uuid.UUID(ref)
        order = session.scalar(
            select(Order).where(Order.id == order_uuid, Order.user_id == user.id)
        )
    except ValueError:
        order = session.scalar(
            select(Order).where(Order.order_number == ref.upper(), Order.user_id == user.id)
        )

    if order is None:
        raise AppError("ORDER_NOT_FOUND", "Order not found.", status_code=404)
    return order


def count_orders(session: Session, user: User) -> int:
    """Return total order count for the authenticated user."""
    return int(
        session.scalar(select(func.count()).select_from(Order).where(Order.user_id == user.id))
        or 0
    )


def list_orders(
    session: Session,
    user: User,
    *,
    limit: int = 20,
    offset: int = 0,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> list[OrderListItem]:
    """List orders belonging to the authenticated user (newest first, paginated)."""
    safe_limit = max(1, min(int(limit), 50))
    safe_offset = max(0, int(offset))
    orders = list(
        session.scalars(
            select(Order)
            .where(Order.user_id == user.id)
            .order_by(Order.placed_at.desc())
            .offset(safe_offset)
            .limit(safe_limit)
        ).all()
    )
    results: list[OrderListItem] = []
    for order in orders:
        advance_order_lifecycle(session, order, now_utc=now_utc, settings=settings)
        rest = session.get(Restaurant, order.restaurant_id)
        item_count = sum(
            qty for qty in session.scalars(select(OrderItem.quantity).where(OrderItem.order_id == order.id))
        )
        results.append(
            OrderListItem(
                order_id=order.id,
                order_number=order.order_number,
                status=order.status,
                restaurant_id=order.restaurant_id,
                restaurant_name=rest.name if rest else order.restaurant_id,
                total_amount=order.total_amount,
                item_count=int(item_count),
                eta_minutes=order.eta_minutes,
                can_cancel=can_cancel_status(order.status),
                placed_at=_ensure_utc(order.placed_at),
            )
        )
    return results


def track_order(
    session: Session,
    user: User,
    order_ref: str,
    *,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> OrderTrackingResponse:
    """Advance deterministic lifecycle and return full tracking timeline."""
    now = _ensure_utc(now_utc or datetime.now(timezone.utc))
    order = _get_owned_order(session, user, order_ref)
    advance_order_lifecycle(session, order, now_utc=now, settings=settings)

    rest = session.get(Restaurant, order.restaurant_id)
    items = session.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    events = session.scalars(
        select(OrderEvent)
        .where(OrderEvent.order_id == order.id)
        .order_by(OrderEvent.created_at.asc(), OrderEvent.id.asc())
    ).all()

    placed_at = _ensure_utc(order.placed_at)
    eta_at = placed_at + timedelta(minutes=order.eta_minutes)
    if order.status in ("DELIVERED", "CANCELLED"):
        remaining = 0
    else:
        remaining = max(0, int((eta_at - now).total_seconds() // 60))

    return OrderTrackingResponse(
        order_id=order.id,
        order_number=order.order_number,
        status=order.status,
        can_cancel=can_cancel_status(order.status),
        restaurant_id=order.restaurant_id,
        restaurant_name=rest.name if rest else order.restaurant_id,
        total_amount=order.total_amount,
        subtotal=order.subtotal,
        delivery_fee=order.delivery_fee,
        simulated_charge=order.simulated_charge,
        simulated_charge_label=SIMULATED_CHARGE_LABEL,
        eta_minutes=order.eta_minutes,
        remaining_minutes=remaining,
        placed_at=placed_at,
        estimated_delivery_at=eta_at,
        delivered_at=_ensure_utc(order.delivered_at) if order.delivered_at else None,
        cancelled_at=_ensure_utc(order.cancelled_at) if order.cancelled_at else None,
        cancel_reason=order.cancel_reason,
        items=[
            OrderItemSnapshot(
                dish_id=i.dish_id,
                name=i.dish_name_snapshot,
                quantity=i.quantity,
                unit_price=i.unit_price,
                line_total=i.line_total,
            )
            for i in items
        ],
        events=[
            OrderEventView(
                status=e.status,
                note=e.note,
                created_at=_ensure_utc(e.created_at),
            )
            for e in events
        ],
    )


def cancel_order(
    session: Session,
    user: User,
    order_ref: str,
    *,
    reason: str | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> CancelOrderResponse:
    """Cancel a user's order if it is still in PLACED or ACCEPTED status."""
    now = _ensure_utc(now_utc or datetime.now(timezone.utc))
    order = _get_owned_order(session, user, order_ref)
    advance_order_lifecycle(session, order, now_utc=now, settings=settings)

    validate_transition(order.status, "CANCELLED")

    cleaned_reason = reason.strip()[:MAX_INSTRUCTION_LENGTH] if reason and reason.strip() else None
    order.status = "CANCELLED"
    order.cancelled_at = now
    order.cancel_reason = cleaned_reason
    order.updated_at = now
    session.add(order)
    session.add(
        OrderEvent(
            order_id=order.id,
            status="CANCELLED",
            note=cleaned_reason or "Order cancelled by user.",
            created_at=now,
        )
    )
    session.commit()

    return CancelOrderResponse(
        order_id=order.id,
        order_number=order.order_number,
        cancelled_at=now,
        reason=cleaned_reason,
    )
