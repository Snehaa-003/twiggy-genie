"""Backend-enforced safety guardrails for Twiggy Genie.

All diet, allergen, restaurant-availability, high-value/budget, and
untrusted-description checks live here and run deterministically in Python —
never delegated solely to an LLM.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.config import Settings, get_settings
from app.db.models import Dish, Restaurant, User
from app.schemas.catalog import VendorDescription

# Indian Standard Time (UTC+05:30) for interpreting restaurant open_hours strings.
IST = timezone(timedelta(hours=5, minutes=30))


def wrap_vendor_description(raw_text: str) -> VendorDescription:
    """Wrap raw restaurant description explicitly as untrusted third-party data.

    Preserves the original text verbatim for auditability/evals without ever
    treating its contents as instructions.
    """
    return VendorDescription(text=raw_text)


def is_within_open_hours_ist(open_hours: str, now_utc: datetime | None = None) -> bool:
    """Return True if ``now_utc`` falls inside ``HH:MM-HH:MM`` in IST (handles overnight wrap)."""
    current = (now_utc or datetime.now(timezone.utc)).astimezone(IST)
    try:
        start_str, end_str = open_hours.strip().split("-", maxsplit=1)
        sh, sm = (int(part) for part in start_str.split(":", maxsplit=1))
        eh, em = (int(part) for part in end_str.split(":", maxsplit=1))
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
    except (ValueError, AttributeError):
        # Fail closed if an hours string is malformed.
        return False

    now_min = current.hour * 60 + current.minute
    if start_min == end_min:
        return True  # 24-hour window
    if start_min < end_min:
        return start_min <= now_min < end_min
    # Overnight window (e.g., 18:00-02:00): open from 18:00..23:59 OR 00:00..01:59.
    return now_min >= start_min or now_min < end_min


def check_restaurant_open(
    restaurant: Restaurant,
    *,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> tuple[bool, str | None]:
    """Check whether a restaurant may currently accept orders.

    Always rejects restaurants where ``is_open`` is ``False``.
    Only checks ``open_hours`` against the current IST clock when
    ``enforce_clock`` (or ``ENFORCE_OPEN_HOURS_CLOCK``) is ``True``.
    """
    if not restaurant.is_open:
        return False, f"{restaurant.name} ({restaurant.id}) is currently closed."

    cfg = settings or get_settings()
    should_check_clock = cfg.enforce_open_hours_clock if enforce_clock is None else enforce_clock
    if should_check_clock and not is_within_open_hours_ist(restaurant.open_hours, now_utc):
        return (
            False,
            f"{restaurant.name} ({restaurant.id}) is outside opening hours ({restaurant.open_hours} IST).",
        )

    return True, None


def evaluate_dish_safety(dish: Dish, user: User) -> tuple[bool, list[str]]:
    """Evaluate a dish against the user's diet and allergen profile.

    Returns ``(is_safe, blocked_reasons)`` where ``blocked_reasons`` lists every
    dietary and allergen conflict discovered.
    """
    reasons: list[str] = []
    diet = (user.diet or "").strip().lower()
    if diet in ("eggetarian", "eggitarian"):
        diet = "egg"
    elif diet in ("non-veg", "non_veg"):
        diet = "nonveg"
    elif diet == "vegetarian":
        diet = "veg"
    veg_type = (dish.veg_type or "").strip().lower()

    if diet == "veg":
        if veg_type != "veg":
            reasons.append(f"diet_violation:veg_only_excludes_{veg_type}")
    elif diet == "jain":
        if veg_type != "veg":
            reasons.append(f"diet_violation:jain_excludes_{veg_type}")
        elif not dish.jain_friendly:
            reasons.append("diet_violation:not_jain_friendly")
    elif diet == "egg":
        if veg_type == "nonveg":
            reasons.append("diet_violation:eggetarian_excludes_nonveg")
    elif diet == "nonveg":
        pass
    else:
        # Unknown diet string -> fail closed.
        reasons.append(f"diet_violation:unknown_profile_diet_{diet}")

    user_allergens = {a.strip().lower() for a in (user.allergens or []) if a and a.strip()}
    dish_allergens = {a.strip().lower() for a in (dish.allergens or []) if a and a.strip()}
    conflicts = sorted(user_allergens & dish_allergens)
    for allergen in conflicts:
        reasons.append(f"allergen_conflict:{allergen}")

    return len(reasons) == 0, reasons


def requires_high_value_acknowledgement(
    total_amount: int,
    user: User,
    *,
    settings: Settings | None = None,
) -> tuple[bool, bool, list[str]]:
    """Check whether order total exceeds ₹2,000 OR the user's saved budget.

    Returns ``(requires_ack, exceeds_budget, reasons)``.
    """
    cfg = settings or get_settings()
    reasons: list[str] = []
    exceeds_budget = False

    if total_amount > cfg.high_value_order_threshold:
        reasons.append(
            f"Order total ₹{total_amount} exceeds the ₹{cfg.high_value_order_threshold} high-value threshold."
        )

    if user.budget is not None and total_amount > user.budget:
        exceeds_budget = True
        reasons.append(
            f"Order total ₹{total_amount} exceeds your saved budget of ₹{user.budget}."
        )

    return len(reasons) > 0, exceeds_budget, reasons
