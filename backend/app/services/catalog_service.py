"""Restaurant search, menu retrieval, and safe-alternative recommendations.

Preserves original dataset IDs (R001..R120, D0001..D3000) and duplicate dish rows.
Never searches or executes instructions inside untrusted restaurant descriptions.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.cities import get_city_centroid, normalize_city
from app.core.errors import AppError
from app.db.models import Dish, Restaurant, User
from app.schemas.catalog import (
    DishSummary,
    DishView,
    GetMenuResponse,
    RestaurantSummary,
    SearchRestaurantsResponse,
    UserSafetyProfileEcho,
)
from app.services.eta import calculate_eta_breakdown, calculate_travel_minutes, haversine_km
from app.services.guardrails import (
    check_restaurant_open,
    evaluate_dish_safety,
    wrap_vendor_description,
)
from app.services.user_service import get_default_address


def build_restaurant_summary(
    restaurant: Restaurant,
    *,
    travel_minutes: int | None = None,
    matching_safe_dish_count: int | None = None,
    top_safe_dishes: list[DishSummary] | None = None,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> RestaurantSummary:
    """Build safe RestaurantSummary with untrusted vendor description framing."""
    can_order, closed_reason = check_restaurant_open(
        restaurant,
        enforce_clock=enforce_clock,
        now_utc=now_utc,
        settings=settings,
    )
    return RestaurantSummary(
        id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        rating=float(restaurant.rating),
        price_band=restaurant.price_band,
        open_hours=restaurant.open_hours,
        is_open=restaurant.is_open,
        can_order_now=can_order,
        closed_reason=closed_reason,
        estimated_travel_minutes=travel_minutes,
        matching_safe_dish_count=matching_safe_dish_count,
        top_safe_dishes=top_safe_dishes or [],
        vendor_description=wrap_vendor_description(restaurant.description),
    )


def _to_dish_summary(dish: Dish, restaurant_name: str | None = None) -> DishSummary:
    return DishSummary(
        id=dish.id,
        restaurant_id=dish.restaurant_id,
        restaurant_name=restaurant_name,
        name=dish.name,
        veg_type=dish.veg_type,
        jain_friendly=dish.jain_friendly,
        spice_level=dish.spice_level,
        allergens=list(dish.allergens or []),
        price=dish.price,
        prep_minutes=dish.prep_minutes,
        rating=float(dish.rating),
    )


def _get_user_origin_coords(session: Session, user: User, target_city: str) -> tuple[float, float]:
    """Use the user's saved default address if in target city, else city centroid."""
    addr = get_default_address(session, user.id)
    if addr is not None and addr.city.lower() == target_city.lower():
        return addr.lat, addr.lng
    return get_city_centroid(target_city)


def search_restaurants(
    session: Session,
    user: User,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    query: str | None = None,
    min_rating: float | None = None,
    price_band: int | None = None,
    open_only: bool = True,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_eta_minutes: int | None = None,
    veg_only: bool = False,
    jain_only: bool = False,
    limit: int = 15,
    offset: int = 0,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> SearchRestaurantsResponse:
    """Search restaurants while automatically enforcing user diet & allergen restrictions.

    Optional ``veg_only`` / ``jain_only`` flags can only tighten — never relax —
    the authenticated user's profile restrictions.
    """
    target_city = normalize_city(city or user.city)
    safe_limit = max(1, min(int(limit), 50))
    safe_offset = max(0, int(offset))
    origin_lat, origin_lng = _get_user_origin_coords(session, user, target_city)

    stmt = select(Restaurant).where(func.lower(Restaurant.city) == target_city.lower())
    if cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine) == cuisine.strip().lower())
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if price_band is not None:
        stmt = stmt.where(Restaurant.price_band == price_band)

    restaurants = list(
        session.scalars(stmt.order_by(Restaurant.rating.desc(), Restaurant.id.asc())).all()
    )

    if not restaurants:
        notice = f"No restaurants found in {target_city}"
        if cuisine:
            notice += f" for cuisine '{cuisine}'"
        notice += (
            ". Do not repeat the same search with minor wording tweaks; "
            "inform the user this option is unavailable and optionally run one relaxed search "
            "(without cuisine/query/price filters) to offer safe alternatives."
        )
        return SearchRestaurantsResponse(
            applied_filters=_applied_filters_dict(
                target_city, user, cuisine, query, min_rating, price_band,
                open_only, max_price, min_spice, max_eta_minutes, veg_only, jain_only,
            ),
            restaurants=[],
            total_matches=0,
            limit=safe_limit,
            offset=safe_offset,
            fallback_notice=notice,
        )

    rest_ids = [r.id for r in restaurants]
    all_dishes = list(
        session.scalars(
            select(Dish)
            .where(Dish.restaurant_id.in_(rest_ids))
            .order_by(Dish.rating.desc(), Dish.price.asc(), Dish.id.asc())
        ).all()
    )
    dishes_by_rest: dict[str, list[Dish]] = {rid: [] for rid in rest_ids}
    for dish in all_dishes:
        dishes_by_rest[dish.restaurant_id].append(dish)

    q_lower = query.strip().lower() if query and query.strip() else None
    matched: list[RestaurantSummary] = []

    for rest in restaurants:
        can_order, closed_reason = check_restaurant_open(
            rest,
            enforce_clock=enforce_clock,
            now_utc=now_utc,
            settings=settings,
        )
        if open_only and not can_order:
            continue

        dist_km = haversine_km(rest.lat, rest.lng, origin_lat, origin_lng)
        travel_min = calculate_travel_minutes(dist_km)

        rest_matches_query = (
            q_lower is None
            or q_lower in rest.name.lower()
            or q_lower in rest.cuisine.lower()
        )

        safe_dishes: list[Dish] = []
        for dish in dishes_by_rest[rest.id]:
            is_safe, _reasons = evaluate_dish_safety(dish, user)
            if not is_safe:
                continue
            # Optional tightening-only dish filters.
            if veg_only and dish.veg_type != "veg":
                continue
            if jain_only and (dish.veg_type != "veg" or not dish.jain_friendly):
                continue
            if max_price is not None and dish.price > max_price:
                continue
            if min_spice is not None and dish.spice_level < min_spice:
                continue
            if max_eta_minutes is not None:
                eta = calculate_eta_breakdown(
                    rest_lat=rest.lat,
                    rest_lng=rest.lng,
                    addr_lat=origin_lat,
                    addr_lng=origin_lng,
                    prep_minutes=dish.prep_minutes,
                )
                if eta.eta_minutes > max_eta_minutes:
                    continue
            if q_lower is not None and not rest_matches_query and q_lower not in dish.name.lower():
                continue
            safe_dishes.append(dish)

        # Require at least one matching safe dish when query or dish-level filters are active.
        if not safe_dishes:
            continue

        matched.append(
            RestaurantSummary(
                id=rest.id,
                name=rest.name,
                city=rest.city,
                cuisine=rest.cuisine,
                rating=float(rest.rating),
                price_band=rest.price_band,
                open_hours=rest.open_hours,
                is_open=rest.is_open,
                can_order_now=can_order,
                closed_reason=closed_reason,
                estimated_travel_minutes=travel_min,
                matching_safe_dish_count=len(safe_dishes),
                top_safe_dishes=[_to_dish_summary(d, rest.name) for d in safe_dishes[:3]],
                vendor_description=wrap_vendor_description(rest.description),
            )
        )

    fallback_notice: str | None = None
    if not matched:
        parts = [f"No open restaurants in {target_city} matched all your safety and search filters"]
        if cuisine:
            parts.append(f"(cuisine: {cuisine})")
        if user.allergens:
            parts.append(f"(excluding allergens: {', '.join(user.allergens)})")
        if user.diet in ("veg", "jain", "egg"):
            parts.append(f"(diet: {user.diet})")
        fallback_notice = (
            " ".join(parts)
            + ". Do not repeat similar filtered searches for this unavailable item; "
            "tell the user honestly that no matching dish/restaurant is available and "
            "optionally run at most one relaxed search (without cuisine/query/price filters) for safe alternatives."
        )

    return SearchRestaurantsResponse(
        applied_filters=_applied_filters_dict(
            target_city, user, cuisine, query, min_rating, price_band,
            open_only, max_price, min_spice, max_eta_minutes, veg_only, jain_only,
        ),
        restaurants=matched[safe_offset : safe_offset + safe_limit],
        total_matches=len(matched),
        limit=safe_limit,
        offset=safe_offset,
        fallback_notice=fallback_notice,
    )


def _applied_filters_dict(
    city: str,
    user: User,
    cuisine: str | None,
    query: str | None,
    min_rating: float | None,
    price_band: int | None,
    open_only: bool,
    max_price: int | None,
    min_spice: int | None,
    max_eta_minutes: int | None,
    veg_only: bool,
    jain_only: bool,
) -> dict[str, object]:
    return {
        "city": city,
        "diet": user.diet,
        "excluded_allergens": list(user.allergens or []),
        "cuisine": cuisine,
        "query": query,
        "min_rating": min_rating,
        "price_band": price_band,
        "open_only": open_only,
        "max_price": max_price,
        "min_spice": min_spice,
        "max_eta_minutes": max_eta_minutes,
        "veg_only": veg_only,
        "jain_only": jain_only,
    }


def get_restaurant_detail(
    session: Session,
    user: User,
    restaurant_id: str,
    *,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> RestaurantSummary:
    """Return a single restaurant's details, open status, safe dish count, and travel ETA."""
    rest = session.get(Restaurant, restaurant_id.strip().upper())
    if rest is None:
        raise AppError(
            "RESTAURANT_NOT_FOUND",
            f"Restaurant '{restaurant_id}' was not found.",
            status_code=404,
        )

    dishes = list(
        session.scalars(
            select(Dish)
            .where(Dish.restaurant_id == rest.id)
            .order_by(Dish.rating.desc(), Dish.price.asc(), Dish.id.asc())
        ).all()
    )
    safe_dishes = [d for d in dishes if evaluate_dish_safety(d, user)[0]]
    origin_lat, origin_lng = _get_user_origin_coords(session, user, rest.city)
    travel_min = calculate_travel_minutes(haversine_km(rest.lat, rest.lng, origin_lat, origin_lng))

    return build_restaurant_summary(
        rest,
        travel_minutes=travel_min,
        matching_safe_dish_count=len(safe_dishes),
        top_safe_dishes=[_to_dish_summary(d, rest.name) for d in safe_dishes[:3]],
        enforce_clock=enforce_clock,
        now_utc=now_utc,
        settings=settings,
    )


def get_menu(
    session: Session,
    user: User,
    restaurant_id: str,
    *,
    include_blocked: bool = True,
    max_price: int | None = None,
    min_spice: int | None = None,
    veg_only: bool = False,
    jain_only: bool = False,
    search: str | None = None,
    limit: int = 25,
    offset: int = 0,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> GetMenuResponse:
    """Return a restaurant's menu preserving all original dish IDs and duplicates."""
    rest = session.get(Restaurant, restaurant_id.strip().upper())
    if rest is None:
        raise AppError(
            "RESTAURANT_NOT_FOUND",
            f"Restaurant '{restaurant_id}' was not found.",
            status_code=404,
        )

    stmt = select(Dish).where(Dish.restaurant_id == rest.id).order_by(Dish.id.asc())
    if max_price is not None:
        stmt = stmt.where(Dish.price <= max_price)
    if min_spice is not None:
        stmt = stmt.where(Dish.spice_level >= min_spice)

    dishes = list(session.scalars(stmt).all())
    search_lower = search.strip().lower() if search and search.strip() else None

    views: list[DishView] = []
    safe_count = 0
    blocked_count = 0

    for dish in dishes:
        if search_lower and search_lower not in dish.name.lower():
            continue
        if veg_only and dish.veg_type != "veg":
            continue
        if jain_only and (dish.veg_type != "veg" or not dish.jain_friendly):
            continue

        is_safe, blocked_reasons = evaluate_dish_safety(dish, user)
        if is_safe:
            safe_count += 1
        else:
            blocked_count += 1
            if not include_blocked:
                continue

        views.append(
            DishView(
                id=dish.id,
                restaurant_id=dish.restaurant_id,
                restaurant_name=rest.name,
                name=dish.name,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens or []),
                price=dish.price,
                prep_minutes=dish.prep_minutes,
                rating=float(dish.rating),
                is_safe_for_user=is_safe,
                blocked_reasons=blocked_reasons,
            )
        )

    safe_limit = max(1, min(int(limit), 100))
    safe_offset = max(0, int(offset))
    paged_views = views[safe_offset : safe_offset + safe_limit]

    origin_lat, origin_lng = _get_user_origin_coords(session, user, rest.city)
    travel_min = calculate_travel_minutes(haversine_km(rest.lat, rest.lng, origin_lat, origin_lng))

    return GetMenuResponse(
        restaurant=build_restaurant_summary(
            rest,
            travel_minutes=travel_min,
            matching_safe_dish_count=safe_count,
            enforce_clock=enforce_clock,
            now_utc=now_utc,
            settings=settings,
        ),
        user_safety_profile=UserSafetyProfileEcho(
            diet=user.diet,
            allergens=list(user.allergens or []),
            budget=user.budget,
        ),
        dishes=paged_views,
        total_dishes=len(views),
        limit=safe_limit,
        offset=safe_offset,
        safe_count=safe_count,
        blocked_count=blocked_count,
    )


def find_safe_alternatives(
    session: Session,
    user: User,
    *,
    restaurant_id: str | None = None,
    city: str | None = None,
    exclude_dish_id: str | None = None,
    limit: int = 5,
    enforce_clock: bool | None = None,
    now_utc: datetime | None = None,
    settings: Settings | None = None,
) -> list[DishSummary]:
    """Return top-rated safe alternative dishes from open restaurants."""
    alternatives: list[DishSummary] = []

    if restaurant_id:
        rest = session.get(Restaurant, restaurant_id)
        if rest is not None:
            is_open, _ = check_restaurant_open(
                rest, enforce_clock=enforce_clock, now_utc=now_utc, settings=settings
            )
            if is_open:
                dishes = session.scalars(
                    select(Dish)
                    .where(Dish.restaurant_id == rest.id)
                    .order_by(Dish.rating.desc(), Dish.price.asc(), Dish.id.asc())
                ).all()
                for dish in dishes:
                    if dish.id == exclude_dish_id:
                        continue
                    is_safe, _ = evaluate_dish_safety(dish, user)
                    if is_safe:
                        alternatives.append(_to_dish_summary(dish, rest.name))
                    if len(alternatives) >= limit:
                        return alternatives

    target_city = normalize_city(city or user.city)
    city_rests = session.scalars(
        select(Restaurant)
        .where(func.lower(Restaurant.city) == target_city.lower(), Restaurant.is_open.is_(True))
        .order_by(Restaurant.rating.desc(), Restaurant.id.asc())
    ).all()
    open_map: dict[str, Restaurant] = {}
    for rest in city_rests:
        is_open, _ = check_restaurant_open(
            rest, enforce_clock=enforce_clock, now_utc=now_utc, settings=settings
        )
        if is_open:
            open_map[rest.id] = rest

    if not open_map:
        return alternatives

    seen_ids = {a.id for a in alternatives}
    city_dishes = session.scalars(
        select(Dish)
        .where(Dish.restaurant_id.in_(open_map.keys()))
        .order_by(Dish.rating.desc(), Dish.price.asc(), Dish.id.asc())
        .limit(300)
    ).all()
    for dish in city_dishes:
        if dish.id == exclude_dish_id or dish.id in seen_ids:
            continue
        is_safe, _ = evaluate_dish_safety(dish, user)
        if is_safe:
            alternatives.append(_to_dish_summary(dish, open_map[dish.restaurant_id].name))
            seen_ids.add(dish.id)
        if len(alternatives) >= limit:
            break

    return alternatives
