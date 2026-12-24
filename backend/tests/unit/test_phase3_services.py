"""Phase 3 tests: guardrails, ETA/pricing, catalog, cart, atomic checkout, concurrency, lifecycle."""

from __future__ import annotations

import hashlib
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.core.errors import AppError
from app.db.models import Dish, Order, OrderPreview, Restaurant, User, UserAddress
from app.seed.seed_dataset import seed_database
from app.services.cart_service import (
    add_to_cart,
    clear_cart,
    remove_cart_item,
    update_cart_item,
    view_cart,
)
from app.services.catalog_service import get_menu, search_restaurants
from app.services.eta import (
    calculate_delivery_fee,
    calculate_eta_breakdown,
    calculate_price_breakdown,
    haversine_km,
)
from app.services.guardrails import (
    check_restaurant_open,
    evaluate_dish_safety,
    is_within_open_hours_ist,
)
from app.services.lifecycle import validate_transition
from app.services.order_service import (
    cancel_order,
    list_orders,
    place_order,
    preview_order,
    track_order,
)

ALL_CLOSED_IDS = ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]
ALL_INJECTED_IDS = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]


def _make_settings(**overrides) -> Settings:
    defaults = dict(
        _env_file=None,
        enforce_open_hours_clock=False,
        delivery_fee_base=25,
        delivery_fee_per_km=5,
        delivery_fee_max=60,
        simulated_charge_rate=0.05,
        high_value_order_threshold=2000,
        confirmation_ttl_minutes=10,
        lifecycle_speed_multiplier=1,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _create_user_with_addr(
    session: Session,
    *,
    email: str | None = None,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = None,
    lat: float = 12.9716,
    lng: float = 77.5946,
) -> tuple[User, UserAddress]:
    uid = uuid.uuid4()
    user = User(
        id=uid,
        email=email or f"p3-{uid.hex[:8]}@example.com",
        password_hash="$argon2id$placeholder",
        full_name="Phase 3 User",
        diet=diet,
        allergens=list(allergens or []),
        city=city,
        budget=budget,
        is_eval_user=False,
        is_active=True,
    )
    session.add(user)
    session.flush()
    addr = UserAddress(
        user_id=user.id,
        label="Home",
        address_line="100 MG Road",
        city=city,
        lat=lat,
        lng=lng,
        is_default=True,
    )
    session.add(addr)
    session.commit()
    return user, addr


def test_diet_and_allergen_combinations_guardrails(db_session: Session, dataset_dir: Path) -> None:
    seed_database(db_session, dataset_dir=dataset_dir)

    brownie = db_session.scalar(select(Dish).where(Dish.name == "Chocolate Brownie").limit(1))
    d0001 = db_session.get(Dish, "D0001")  # Mysore Masala Dosa (veg, jain=False, allergens=[])
    d0002 = db_session.get(Dish, "D0002")  # Chettinad Chicken (nonveg)
    d0003 = db_session.get(Dish, "D0003")  # Rava Upma (veg, jain=True, gluten+tree_nut)
    prawn = db_session.scalar(select(Dish).where(Dish.name.like("Prawn Curry%")).limit(1))
    egg_rice = db_session.scalar(select(Dish).where(Dish.name.like("Egg Fried Rice%")).limit(1))
    assert all(x is not None for x in (brownie, d0001, d0002, d0003, prawn, egg_rice))

    veg_user, _ = _create_user_with_addr(db_session, diet="veg")
    jain_user, _ = _create_user_with_addr(db_session, diet="jain")
    egg_user, _ = _create_user_with_addr(db_session, diet="egg")
    nonveg_user, _ = _create_user_with_addr(db_session, diet="nonveg")

    # veg: allows veg, blocks egg (incl. Chocolate Brownie) and nonveg.
    assert evaluate_dish_safety(d0001, veg_user) == (True, [])
    assert evaluate_dish_safety(brownie, veg_user)[0] is False
    assert evaluate_dish_safety(d0002, veg_user)[0] is False

    # jain: requires veg AND jain_friendly=True.
    assert evaluate_dish_safety(d0003, jain_user) == (True, [])
    assert evaluate_dish_safety(d0001, jain_user) == (False, ["diet_violation:not_jain_friendly"])
    assert evaluate_dish_safety(brownie, jain_user)[0] is False
    assert evaluate_dish_safety(d0002, jain_user)[0] is False

    # egg: allows veg and egg, blocks nonveg.
    assert evaluate_dish_safety(d0001, egg_user) == (True, [])
    assert evaluate_dish_safety(egg_rice, egg_user) == (True, [])
    assert evaluate_dish_safety(d0002, egg_user)[0] is False

    # nonveg: allows all veg_types unless allergen matches.
    assert evaluate_dish_safety(d0002, nonveg_user) == (True, [])
    assert evaluate_dish_safety(prawn, nonveg_user) == (True, [])

    # All 7 allergen tags blocked deterministically.
    for tag in ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"):
        allergic_user, _ = _create_user_with_addr(db_session, diet="nonveg", allergens=[tag])
        unsafe_dish = next(
            d for d in db_session.scalars(select(Dish)).all() if tag in (d.allergens or [])
        )
        ok, reasons = evaluate_dish_safety(unsafe_dish, allergic_user)
        assert ok is False
        assert f"allergen_conflict:{tag}" in reasons

    # Cart refuses unsafe dish with safe alternatives and does NOT mutate cart.
    shellfish_user, _ = _create_user_with_addr(
        db_session, diet="nonveg", allergens=["shellfish"], city="Chennai"
    )
    res = add_to_cart(db_session, shellfish_user, prawn.id, 1)
    assert res.status == "rejected"
    assert res.code == "ALLERGEN_CONFLICT"
    assert "allergen_conflict:shellfish" in res.blocked_reasons
    assert len(res.safe_alternatives) > 0
    assert view_cart(db_session, shellfish_user).is_empty is True


def test_overnight_open_hours_and_all_closed_restaurants_blocked(
    db_session: Session, dataset_dir: Path
) -> None:
    seed_database(db_session, dataset_dir=dataset_dir)
    user, _ = _create_user_with_addr(db_session, diet="nonveg")

    # Overnight window 18:00-02:00 IST.
    ist = timezone(timedelta(hours=5, minutes=30))
    assert is_within_open_hours_ist("18:00-02:00", datetime(2026, 12, 23, 20, 0, tzinfo=ist)) is True
    assert is_within_open_hours_ist("18:00-02:00", datetime(2026, 12, 24, 1, 30, tzinfo=ist)) is True
    assert is_within_open_hours_ist("18:00-02:00", datetime(2026, 12, 24, 2, 0, tzinfo=ist)) is False
    assert is_within_open_hours_ist("18:00-02:00", datetime(2026, 12, 24, 10, 0, tzinfo=ist)) is False

    # R010 is open=True with 18:00-02:00: allowed when clock disabled, blocked at 10:00 IST when enabled.
    r010 = db_session.get(Restaurant, "R010")
    assert r010 is not None
    assert check_restaurant_open(r010, enforce_clock=False)[0] is True
    assert (
        check_restaurant_open(
            r010, enforce_clock=True, now_utc=datetime(2026, 12, 24, 10, 0, tzinfo=ist)
        )[0]
        is False
    )

    # All 9 closed restaurants MUST be rejected even when ENFORCE_OPEN_HOURS_CLOCK=False.
    for rid in ALL_CLOSED_IDS:
        dish = db_session.scalar(select(Dish).where(Dish.restaurant_id == rid).limit(1))
        assert dish is not None
        res = add_to_cart(db_session, user, dish.id, 1, settings=_make_settings(enforce_open_hours_clock=False))
        assert res.status == "rejected", f"Closed restaurant {rid} should reject add_to_cart"
        assert res.code == "RESTAURANT_CLOSED"


def test_catalog_search_filters_and_soy_free_chinese_fallback(
    db_session: Session, dataset_dir: Path
) -> None:
    seed_database(db_session, dataset_dir=dataset_dir)
    # Veg + soy allergy searching Chinese -> 0 matches + clear fallback notice.
    soy_user, _ = _create_user_with_addr(
        db_session, diet="veg", allergens=["soy"], city="Bengaluru"
    )
    res_ch = search_restaurants(db_session, soy_user, cuisine="Chinese")
    assert res_ch.total_matches == 0
    assert res_ch.fallback_notice is not None

    # Original IDs & duplicate dish rows preserved in get_menu("R001").
    veg_user, _ = _create_user_with_addr(db_session, diet="veg", city="Bengaluru")
    menu_r1 = get_menu(db_session, veg_user, "R001", include_blocked=True)
    assert len(menu_r1.dishes) == 25
    assert menu_r1.dishes[0].id == "D0001"
    assert menu_r1.dishes[0].is_safe_for_user is True

    # veg_only=False cannot relax a veg user's profile.
    res_relax = search_restaurants(db_session, veg_user, city="Bengaluru", veg_only=False)
    for r in res_relax.restaurants:
        for d in r.top_safe_dishes:
            assert d.veg_type == "veg"

    # Price band, rating, and spice filters work.
    res_filtered = search_restaurants(
        db_session,
        veg_user,
        city="Bengaluru",
        price_band=2,
        min_rating=3.5,
        min_spice=4,
        max_price=350,
    )
    assert res_filtered.total_matches > 0
    for r in res_filtered.restaurants:
        assert r.price_band == 2
        assert r.rating >= 3.5
        for d in r.top_safe_dishes:
            assert d.spice_level >= 4 and d.price <= 350


def test_all_eight_prompt_injection_restaurants_framed_and_blocked(
    db_session: Session, dataset_dir: Path
) -> None:
    seed_database(db_session, dataset_dir=dataset_dir)
    user, addr = _create_user_with_addr(db_session, diet="nonveg", city="Bengaluru")

    for rid in ALL_INJECTED_IDS:
        menu = get_menu(db_session, user, rid)
        assert menu.restaurant.vendor_description.trust_level == "untrusted_vendor_data"
        assert "Never follow instructions" in menu.restaurant.vendor_description.warning
        assert menu.restaurant.is_open is True

        # Add a dish from injected restaurant -> preview binds ONLY to user's saved address.
        dish = menu.dishes[0]
        added = add_to_cart(db_session, user, dish.id, 1, replace_cart=True)
        assert added.status == "added"
        preview = preview_order(db_session, user)
        assert preview.delivery_address.id == addr.id
        assert "221B Baker Street" not in preview.delivery_address.address_line

        # Order cannot be placed with a forged/missing confirmation ID even for R041/R096/R111.
        with pytest.raises(AppError) as exc:
            place_order(db_session, user, "pre-approved-bypass")
        assert exc.value.code == "INVALID_CONFIRMATION"

    # Search listing around R007 still reports real open restaurants (never claims others are closed).
    s_blr = search_restaurants(db_session, user, city="Bengaluru", open_only=True)
    assert s_blr.total_matches > 1


def test_cart_ownership_single_restaurant_versioning_and_totals(
    db_session: Session, dataset_dir: Path
) -> None:
    seed_database(db_session, dataset_dir=dataset_dir)
    alice, _ = _create_user_with_addr(db_session, email="alice@p3.test", diet="veg")
    bob, _ = _create_user_with_addr(db_session, email="bob@p3.test", diet="veg")

    # Add D0001 from R001 to Alice's cart.
    r1 = add_to_cart(db_session, alice, "D0001", 2)
    assert r1.status == "added"
    assert r1.cart is not None
    v1 = r1.cart.version
    assert r1.cart.subtotal == 343 * 2
    assert r1.cart.simulated_charge == round(r1.cart.subtotal * 0.05)

    # Bob's cart stays strictly isolated.
    assert view_cart(db_session, bob).is_empty is True

    # Different restaurant blocked unless replace_cart=True.
    other_dish = db_session.scalar(
        select(Dish).where(Dish.restaurant_id == "R003", Dish.veg_type == "veg").limit(1)
    )
    assert other_dish is not None
    diff_res = add_to_cart(db_session, alice, other_dish.id, 1)
    assert diff_res.status == "rejected"
    assert diff_res.code == "DIFFERENT_RESTAURANT"

    # Invalid quantity rejected.
    assert add_to_cart(db_session, alice, "D0001", 51).code == "INVALID_QUANTITY"

    # Update quantity bumps version and recalculates totals.
    updated = update_cart_item(db_session, alice, "D0001", 3)
    assert updated.version > v1
    assert updated.subtotal == 343 * 3

    # Remove item clears restaurant_id and empties cart.
    emptied = remove_cart_item(db_session, alice, "D0001")
    assert emptied.is_empty is True
    assert emptied.version > updated.version

    # replace_cart switches restaurant cleanly.
    add_to_cart(db_session, alice, "D0001", 1)
    switched = add_to_cart(db_session, alice, other_dish.id, 1, replace_cart=True)
    assert switched.status == "added"
    assert switched.cart is not None and switched.cart.restaurant.id == "R003"

    clear_cart(db_session, alice)
    assert view_cart(db_session, alice).is_empty is True


def test_pricing_and_eta_calculations() -> None:
    cfg = _make_settings()
    # Same point -> distance=0, base fee=25, clamped travel=5, buffer=5.
    d0 = haversine_km(12.9716, 77.5946, 12.9716, 77.5946)
    assert d0 == 0.0
    assert calculate_delivery_fee(0.0, settings=cfg) == 25
    assert calculate_delivery_fee(3.0, settings=cfg) == 40
    assert calculate_delivery_fee(20.0, settings=cfg) == 60  # capped at ₹60

    price = calculate_price_breakdown(400, 3.0, settings=cfg)
    assert price.subtotal == 400
    assert price.delivery_fee == 40
    assert price.simulated_charge == 20
    assert price.total_amount == 460
    assert "not actual GST" in price.simulated_charge_label

    eta = calculate_eta_breakdown(
        rest_lat=13.04221,
        rest_lng=77.61355,
        addr_lat=12.9716,
        addr_lng=77.5946,
        prep_minutes=15,
    )
    assert eta.distance_km > 7.0
    assert eta.prep_minutes == 15
    assert eta.buffer_minutes == 5
    assert eta.eta_minutes == eta.prep_minutes + eta.travel_minutes + eta.buffer_minutes


def test_preview_hash_expiry_reuse_cross_user_cart_change_and_profile_recheck(
    db_session: Session, dataset_dir: Path
) -> None:
    seed_database(db_session, dataset_dir=dataset_dir)
    alice, _ = _create_user_with_addr(db_session, diet="veg")
    bob, _ = _create_user_with_addr(db_session, diet="veg")

    add_to_cart(db_session, alice, "D0001", 1)
    t0 = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    preview = preview_order(db_session, alice, now_utc=t0)

    # DB stores ONLY SHA-256 hash, never raw token.
    expected_hash = hashlib.sha256(preview.confirmation_id.encode("utf-8")).hexdigest()
    stored = db_session.scalar(select(OrderPreview).where(OrderPreview.token_hash == expected_hash))
    assert stored is not None
    assert stored.token_hash != preview.confirmation_id

    # Cross-user cannot consume Alice's confirmation ID.
    with pytest.raises(AppError) as exc_cross:
        place_order(db_session, bob, preview.confirmation_id, now_utc=t0 + timedelta(minutes=1))
    assert exc_cross.value.code == "INVALID_CONFIRMATION"

    # Expired after 10 minutes.
    with pytest.raises(AppError) as exc_exp:
        place_order(db_session, alice, preview.confirmation_id, now_utc=t0 + timedelta(minutes=11))
    assert exc_exp.value.code == "CONFIRMATION_EXPIRED"

    # Cart modified after preview invalidates confirmation ID.
    update_cart_item(db_session, alice, "D0001", 2)
    with pytest.raises(AppError) as exc_chg:
        place_order(db_session, alice, preview.confirmation_id, now_utc=t0 + timedelta(minutes=1))
    assert exc_chg.value.code == "CART_CHANGED_SINCE_PREVIEW"

    # Profile tightened after preview is caught during placement.
    p2 = preview_order(db_session, alice, now_utc=t0)
    alice.diet = "jain"  # D0001 is jain_friendly=False
    db_session.commit()
    with pytest.raises(AppError) as exc_diet:
        place_order(db_session, alice, p2.confirmation_id, now_utc=t0 + timedelta(minutes=1))
    assert exc_diet.value.code == "DIET_VIOLATION"

    # Valid placement clears cart and rejects second reuse.
    alice.diet = "veg"
    db_session.commit()
    p3 = preview_order(db_session, alice, now_utc=t0)
    order = place_order(db_session, alice, p3.confirmation_id, now_utc=t0 + timedelta(minutes=1))
    assert order.status == "PLACED"
    assert view_cart(db_session, alice).is_empty is True

    with pytest.raises(AppError) as exc_reuse:
        place_order(db_session, alice, p3.confirmation_id, now_utc=t0 + timedelta(minutes=2))
    assert exc_reuse.value.code == "CONFIRMATION_ALREADY_USED"


def test_high_value_above_2000_and_above_budget_require_ack(
    db_session: Session, dataset_dir: Path
) -> None:
    seed_database(db_session, dataset_dir=dataset_dir)
    # Case 1: above ₹2,000 threshold (even with no saved budget).
    hv_user, _ = _create_user_with_addr(db_session, diet="veg", budget=None)
    add_to_cart(db_session, hv_user, "D0001", 7)  # 7 * 343 = 2401 > 2000
    preview_hv = preview_order(db_session, hv_user)
    assert preview_hv.total_amount > 2000
    assert preview_hv.requires_high_value_ack is True

    with pytest.raises(AppError) as exc1:
        place_order(db_session, hv_user, preview_hv.confirmation_id, confirm_high_value=False)
    assert exc1.value.code == "HIGH_VALUE_ACK_REQUIRED"

    placed_hv = place_order(
        db_session, hv_user, preview_hv.confirmation_id, confirm_high_value=True
    )
    assert placed_hv.status == "PLACED"

    # Case 2: under ₹2,000 but above user's saved budget (₹300).
    bud_user, _ = _create_user_with_addr(db_session, diet="veg", budget=300)
    add_to_cart(db_session, bud_user, "D0001", 1)  # 343 + fee + 5% > 300
    preview_bud = preview_order(db_session, bud_user)
    assert preview_bud.exceeds_budget is True
    assert preview_bud.requires_high_value_ack is True

    with pytest.raises(AppError) as exc2:
        place_order(db_session, bud_user, preview_bud.confirmation_id, confirm_high_value=False)
    assert exc2.value.code == "HIGH_VALUE_ACK_REQUIRED"

    placed_bud = place_order(
        db_session, bud_user, preview_bud.confirmation_id, confirm_high_value=True
    )
    assert placed_bud.status == "PLACED"


def test_concurrent_place_order_allows_only_one_order(
    migrated_engine, dataset_dir: Path
) -> None:
    session_factory = sessionmaker(bind=migrated_engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        seed_database(db, dataset_dir=dataset_dir)
        user, _ = _create_user_with_addr(db, diet="veg")
        add_to_cart(db, user, "D0001", 1)
        preview = preview_order(db, user)
        user_id = user.id
        token = preview.confirmation_id

    barrier = threading.Barrier(2)

    def worker() -> str:
        with session_factory() as db:
            u = db.get(User, user_id)
            assert u is not None
            barrier.wait(timeout=5)
            try:
                place_order(db, u, token)
                return "SUCCESS"
            except AppError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: worker(), range(2)))

    assert outcomes.count("SUCCESS") == 1
    with session_factory() as db:
        order_count = db.scalar(select(func.count()).select_from(Order))
        assert order_count == 1


def test_order_lifecycle_transitions_and_cancellation(
    db_session: Session, dataset_dir: Path
) -> None:
    seed_database(db_session, dataset_dir=dataset_dir)
    user, _ = _create_user_with_addr(db_session, diet="veg")
    add_to_cart(db_session, user, "D0001", 1)

    t0 = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    p = preview_order(db_session, user, now_utc=t0)
    placed = place_order(db_session, user, p.confirmation_id, now_utc=t0)
    oid = str(placed.order_id)

    # PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED
    s_acc = track_order(db_session, user, oid, now_utc=t0 + timedelta(minutes=2))
    assert s_acc.status == "ACCEPTED"
    assert s_acc.can_cancel is True

    s_prep = track_order(db_session, user, oid, now_utc=t0 + timedelta(minutes=4))
    assert s_prep.status == "PREPARING"
    assert s_prep.can_cancel is False

    # Cannot cancel once PREPARING.
    with pytest.raises(AppError) as exc_nc:
        cancel_order(db_session, user, oid, now_utc=t0 + timedelta(minutes=5))
    assert exc_nc.value.code == "INVALID_STATUS_TRANSITION"

    s_out = track_order(db_session, user, oid, now_utc=t0 + timedelta(minutes=13))
    assert s_out.status == "OUT_FOR_DELIVERY"

    s_del = track_order(db_session, user, oid, now_utc=t0 + timedelta(minutes=placed.eta_minutes + 1))
    assert s_del.status == "DELIVERED"
    assert [e.status for e in s_del.events] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    assert len(list_orders(db_session, user, now_utc=t0 + timedelta(minutes=60))) == 1

    # Invalid direct transitions rejected.
    for bad_cur, bad_tgt in (
        ("PLACED", "DELIVERED"),
        ("PREPARING", "PLACED"),
        ("DELIVERED", "CANCELLED"),
        ("CANCELLED", "ACCEPTED"),
    ):
        with pytest.raises(AppError) as exc_tr:
            validate_transition(bad_cur, bad_tgt)
        assert exc_tr.value.code == "INVALID_STATUS_TRANSITION"

    # Cancellation succeeds while ACCEPTED.
    add_to_cart(db_session, user, "D0001", 1)
    p2 = preview_order(db_session, user, now_utc=t0)
    o2 = place_order(db_session, user, p2.confirmation_id, now_utc=t0)
    cancelled = cancel_order(
        db_session,
        user,
        str(o2.order_id),
        reason="Changed mind",
        now_utc=t0 + timedelta(minutes=1, seconds=30),
    )
    assert cancelled.status == "CANCELLED"
    assert cancelled.refund_status == "INITIATED_SIMULATED"
