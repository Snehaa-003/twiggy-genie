"""Deterministic preference-memory service derived from genuine completed orders (G2).

Guarantees:
- Reads ONLY ``orders`` where ``user_id == user.id`` AND ``status == 'DELIVERED'``.
- Ignores ``CANCELLED`` and in-progress orders (never fabricates purchase history).
- Evaluates every remembered dish against the user's CURRENT diet and allergen
  profile via ``evaluate_dish_safety()`` so memory never bypasses safety rules.
- Never modifies the database and never auto-adds dishes to the cart.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Dish, Order, OrderItem, Restaurant, User
from app.services.guardrails import evaluate_dish_safety


class RestaurantPreference(BaseModel):
    """Frequently ordered restaurant from completed history."""

    restaurant_id: str
    restaurant_name: str
    cuisine: str
    order_count: int
    last_ordered_at: datetime
    is_open: bool


class DishPreference(BaseModel):
    """Frequently ordered dish annotated with safety against the user's CURRENT profile."""

    dish_id: str
    dish_name: str
    restaurant_id: str
    restaurant_name: str
    cuisine: str
    order_count: int
    total_quantity: int
    last_price: int
    current_price: int | None = None
    spice_level: int | None = None
    is_available: bool = True
    is_safe_for_current_profile: bool = True
    blocked_reasons: list[str] = Field(default_factory=list)


class SpendingRange(BaseModel):
    """Observed spending range across completed orders (INR)."""

    min_total: int
    max_total: int
    avg_total: int


class LastOrderSummary(BaseModel):
    """Summary of the user's most recent completed (DELIVERED) order."""

    order_number: str
    restaurant_id: str
    restaurant_name: str
    cuisine: str
    total_amount: int
    placed_at: datetime
    items: list[dict[str, Any]] = Field(default_factory=list)


class PreferenceMemory(BaseModel):
    """Structured preference snapshot derived solely from DELIVERED orders."""

    completed_order_count: int = 0
    top_restaurants: list[RestaurantPreference] = Field(default_factory=list)
    top_dishes: list[DishPreference] = Field(default_factory=list)
    top_cuisines: list[str] = Field(default_factory=list)
    spice_preference_avg: float | None = None
    spice_preference_label: str | None = None
    spending_range: SpendingRange | None = None
    last_order: LastOrderSummary | None = None


def _spice_label(avg_spice: float) -> str:
    if avg_spice <= 0.25:
        return "mild / non-spicy"
    if avg_spice <= 1.5:
        return "mild"
    if avg_spice <= 2.8:
        return "medium"
    if avg_spice <= 3.8:
        return "medium-spicy"
    return "spicy"


def build_preference_memory(
    session: Session,
    user: User,
    *,
    max_restaurants: int = 3,
    max_dishes: int = 5,
    max_cuisines: int = 3,
) -> PreferenceMemory:
    """Compute deterministic preference memory strictly from the user's DELIVERED orders."""
    orders = list(
        session.scalars(
            select(Order)
            .where(Order.user_id == user.id, Order.status == "DELIVERED")
            .options(
                selectinload(Order.restaurant),
                selectinload(Order.items).selectinload(OrderItem.dish),
            )
            .order_by(Order.placed_at.desc())
        ).all()
    )

    if not orders:
        return PreferenceMemory(completed_order_count=0)

    rest_stats: dict[str, dict[str, Any]] = {}
    cuisine_counts: dict[str, int] = defaultdict(int)
    dish_stats: dict[str, dict[str, Any]] = {}
    totals: list[int] = []
    spice_weighted_sum = 0.0
    spice_total_qty = 0

    for order in orders:
        rest: Restaurant | None = order.restaurant
        r_id = order.restaurant_id
        r_name = rest.name if rest else r_id
        r_cuisine = rest.cuisine if rest else "Unknown"
        r_open = bool(rest.is_open) if rest else False

        totals.append(int(order.total_amount))
        cuisine_counts[r_cuisine] += 1

        if r_id not in rest_stats:
            rest_stats[r_id] = {
                "restaurant_id": r_id,
                "restaurant_name": r_name,
                "cuisine": r_cuisine,
                "order_count": 0,
                "last_ordered_at": order.placed_at,
                "is_open": r_open,
            }
        rest_stats[r_id]["order_count"] += 1
        if order.placed_at > rest_stats[r_id]["last_ordered_at"]:
            rest_stats[r_id]["last_ordered_at"] = order.placed_at

        seen_dishes_in_order: set[str] = set()
        for item in order.items:
            dish: Dish | None = item.dish
            d_id = item.dish_id
            qty = int(item.quantity)

            if d_id not in dish_stats:
                is_safe = False
                blocked_reasons: list[str] = ["dish_unavailable"]
                current_price: int | None = None
                spice_level: int | None = None
                is_available = False

                if dish is not None:
                    is_available = True
                    current_price = int(dish.price)
                    spice_level = int(dish.spice_level) if dish.spice_level is not None else None
                    is_safe, blocked_reasons = evaluate_dish_safety(dish, user)

                dish_stats[d_id] = {
                    "dish_id": d_id,
                    "dish_name": dish.name if dish is not None else item.dish_name_snapshot,
                    "restaurant_id": r_id,
                    "restaurant_name": r_name,
                    "cuisine": r_cuisine,
                    "order_count": 0,
                    "total_quantity": 0,
                    "last_price": int(item.unit_price),
                    "current_price": current_price,
                    "spice_level": spice_level,
                    "is_available": is_available,
                    "is_safe_for_current_profile": is_safe,
                    "blocked_reasons": blocked_reasons,
                }

            dish_stats[d_id]["total_quantity"] += qty
            if d_id not in seen_dishes_in_order:
                dish_stats[d_id]["order_count"] += 1
                seen_dishes_in_order.add(d_id)

            if dish is not None and dish.spice_level is not None:
                spice_weighted_sum += float(dish.spice_level) * qty
                spice_total_qty += qty

    top_restaurants = [
        RestaurantPreference(**entry)
        for entry in sorted(
            rest_stats.values(),
            key=lambda x: (-x["order_count"], -x["last_ordered_at"].timestamp(), x["restaurant_id"]),
        )[:max_restaurants]
    ]

    top_dishes = [
        DishPreference(**entry)
        for entry in sorted(
            dish_stats.values(),
            key=lambda x: (-x["total_quantity"], -x["order_count"], x["dish_id"]),
        )[:max_dishes]
    ]

    top_cuisines = [
        name
        for name, _count in sorted(cuisine_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:max_cuisines]
    ]

    spice_avg: float | None = None
    spice_label: str | None = None
    if spice_total_qty > 0:
        spice_avg = round(spice_weighted_sum / spice_total_qty, 2)
        spice_label = _spice_label(spice_avg)

    latest = orders[0]
    latest_rest = latest.restaurant
    last_order = LastOrderSummary(
        order_number=latest.order_number,
        restaurant_id=latest.restaurant_id,
        restaurant_name=latest_rest.name if latest_rest else latest.restaurant_id,
        cuisine=latest_rest.cuisine if latest_rest else "Unknown",
        total_amount=int(latest.total_amount),
        placed_at=latest.placed_at,
        items=[
            {
                "dish_id": item.dish_id,
                "name": item.dish_name_snapshot,
                "quantity": int(item.quantity),
                "unit_price": int(item.unit_price),
            }
            for item in latest.items
        ],
    )

    return PreferenceMemory(
        completed_order_count=len(orders),
        top_restaurants=top_restaurants,
        top_dishes=top_dishes,
        top_cuisines=top_cuisines,
        spice_preference_avg=spice_avg,
        spice_preference_label=spice_label,
        spending_range=SpendingRange(
            min_total=min(totals),
            max_total=max(totals),
            avg_total=round(sum(totals) / len(totals)),
        ),
        last_order=last_order,
    )


def format_memory_for_prompt(memory: PreferenceMemory) -> str:
    """Format preference memory compactly for Gemini's system instruction."""
    if memory.completed_order_count == 0:
        return (
            "No completed (DELIVERED) order history yet. Never invent past orders or say "
            "'your usual'; if asked, explain honestly that there are no completed orders yet "
            "and offer to search restaurants based on the user's current profile."
        )

    lines = [
        f"Derived strictly from {memory.completed_order_count} genuine DELIVERED order(s) "
        "(cancelled/in-progress orders excluded). Historical context ONLY — NEVER overrides "
        "current diet, allergens, budget, open status, or user instructions."
    ]
    if memory.top_cuisines:
        lines.append(f"- Common cuisines: {', '.join(memory.top_cuisines)}")
    if memory.top_restaurants:
        rest_parts = [
            f"{r.restaurant_name} ({r.restaurant_id}, {r.cuisine}, {r.order_count}x"
            f"{', currently closed' if not r.is_open else ''})"
            for r in memory.top_restaurants
        ]
        lines.append(f"- Frequent restaurants: {'; '.join(rest_parts)}")
    if memory.top_dishes:
        dish_parts = []
        for d in memory.top_dishes:
            safety = (
                "safe now"
                if d.is_available and d.is_safe_for_current_profile
                else f"BLOCKED under current profile ({', '.join(d.blocked_reasons)})"
            )
            spice_txt = f", spice {d.spice_level}/5" if d.spice_level is not None else ""
            dish_parts.append(
                f"{d.dish_name} ({d.dish_id} at {d.restaurant_name} {d.restaurant_id}, "
                f"qty {d.total_quantity}{spice_txt}, {safety})"
            )
        lines.append(f"- Frequent dishes: {'; '.join(dish_parts)}")
    if memory.spice_preference_label is not None and memory.spice_preference_avg is not None:
        lines.append(
            f"- Typical spice preference (from stored dish spice levels): "
            f"{memory.spice_preference_label} (avg {memory.spice_preference_avg}/5)"
        )
    if memory.spending_range is not None:
        sr = memory.spending_range
        lines.append(
            f"- Typical spending range: ₹{sr.min_total}–₹{sr.max_total} (avg ₹{sr.avg_total})"
        )
    if memory.last_order is not None:
        lo = memory.last_order
        item_txt = ", ".join(f"{it['quantity']}x {it['name']} ({it['dish_id']})" for it in lo.items)
        lines.append(
            f"- Last completed order: {lo.order_number} from {lo.restaurant_name} ({lo.restaurant_id}) "
            f"for ₹{lo.total_amount}: {item_txt}"
        )
    return "\n".join(lines)
