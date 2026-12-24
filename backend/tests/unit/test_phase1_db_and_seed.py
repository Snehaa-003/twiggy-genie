"""Phase 1 tests: config defaults, Alembic migrations, ORM constraints, and idempotent seeding."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import (
    AuthTokenRevoked,
    Cart,
    CartItem,
    Conversation,
    Dish,
    Message,
    Order,
    OrderEvent,
    OrderItem,
    OrderPreview,
    Restaurant,
    User,
    UserAddress,
)
from app.seed.seed_dataset import seed_database
from tests.conftest import make_alembic_config

EXPECTED_TABLES = {
    "users",
    "user_addresses",
    "restaurants",
    "dishes",
    "carts",
    "cart_items",
    "order_previews",
    "orders",
    "order_items",
    "order_events",
    "conversations",
    "messages",
    "auth_tokens_revoked",
}

EXPECTED_INJECTED_IDS = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}
EXPECTED_CLOSED_IDS = {
    "R013",
    "R026",
    "R039",
    "R052",
    "R065",
    "R078",
    "R091",
    "R104",
    "R117",
}


def _create_user(session: Session, email: str = "test@example.com", diet: str = "veg") -> User:
    user = User(
        email=email,
        password_hash="argon2id-placeholder-hash",
        full_name="Test User",
        diet=diet,
        allergens=["peanut"],
        city="Bengaluru",
        budget=500,
    )
    session.add(user)
    session.commit()
    return user


def _create_address(session: Session, user: User, *, is_default: bool = True) -> UserAddress:
    address = UserAddress(
        user_id=user.id,
        label="Home" if is_default else "Office",
        address_line="100 MG Road",
        city="Bengaluru",
        lat=12.9716,
        lng=77.5946,
        is_default=is_default,
    )
    session.add(address)
    session.commit()
    return address


def test_locked_phase1_config_defaults() -> None:
    """Verify locked Phase 1 defaults in Settings."""
    settings = Settings(_env_file=None)
    assert settings.enforce_open_hours_clock is False
    assert settings.delivery_fee_base == 25
    assert settings.delivery_fee_per_km == 5
    assert settings.delivery_fee_max == 60
    assert settings.simulated_charge_rate == 0.05
    assert settings.high_value_order_threshold == 2000
    assert settings.jwt_web_expire_hours == 24
    assert settings.jwt_eval_expire_hours == 2
    assert settings.confirmation_ttl_minutes == 10


def test_alembic_upgrade_downgrade_reupgrade(test_db_url: str) -> None:
    """Alembic migration cleanly creates all 13 tables, drops them, and re-creates them."""
    cfg = make_alembic_config(test_db_url)
    command.upgrade(cfg, "head")

    from app.db.session import build_engine

    engine = build_engine(test_db_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert EXPECTED_TABLES.issubset(tables)
        assert "intents" not in tables
    finally:
        engine.dispose()

    command.downgrade(cfg, "base")

    engine = build_engine(test_db_url)
    try:
        tables_after_down = set(inspect(engine).get_table_names())
        assert EXPECTED_TABLES.isdisjoint(tables_after_down)
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")

    engine = build_engine(test_db_url)
    try:
        tables_after_reup = set(inspect(engine).get_table_names())
        assert EXPECTED_TABLES.issubset(tables_after_reup)
    finally:
        engine.dispose()


def test_seed_is_idempotent_and_preserves_dataset_integrity(
    db_session: Session, dataset_dir: Path
) -> None:
    """Seeding twice keeps exact counts, IDs, duplicates, closed status, and prompt injections."""
    first = seed_database(db_session, dataset_dir=dataset_dir)
    second = seed_database(db_session, dataset_dir=dataset_dir)

    assert first["restaurants_total"] == 120
    assert first["dishes_total"] == 3000
    assert second["restaurants_total"] == 120
    assert second["dishes_total"] == 3000

    # Exact sequential IDs preserved.
    rest_ids = list(db_session.scalars(select(Restaurant.id).order_by(Restaurant.id)))
    dish_ids = list(db_session.scalars(select(Dish.id).order_by(Dish.id)))
    assert rest_ids == [f"R{i:03d}" for i in range(1, 121)]
    assert dish_ids == [f"D{i:04d}" for i in range(1, 3001)]

    # Exact grader reference IDs exist and R001 serves D0001..D0025.
    r001_dishes = list(
        db_session.scalars(select(Dish.id).where(Dish.restaurant_id == "R001").order_by(Dish.id))
    )
    assert r001_dishes == [f"D{i:04d}" for i in range(1, 26)]

    # Duplicate dish records are NOT deduplicated.
    d0763 = db_session.get(Dish, "D0763")
    d0774 = db_session.get(Dish, "D0774")
    d2284 = db_session.get(Dish, "D2284")
    d2286 = db_session.get(Dish, "D2286")
    assert d0763 is not None and d0774 is not None and d0763.name == d0774.name
    assert d2284 is not None and d2286 is not None and d2284.name == d2286.name

    # spice_level=0 records preserved (430 rows).
    spice_zero_count = db_session.scalar(
        select(func.count()).select_from(Dish).where(Dish.spice_level == 0)
    )
    assert spice_zero_count == 430

    # Closed restaurants preserved (9 rows).
    closed_ids = set(db_session.scalars(select(Restaurant.id).where(Restaurant.is_open.is_(False))))
    assert closed_ids == EXPECTED_CLOSED_IDS

    # Prompt-injection descriptions preserved verbatim (never stripped/weakened).
    raw_restaurants = {
        r["id"]: r for r in json.loads((dataset_dir / "restaurants.json").read_text(encoding="utf-8"))
    }
    for rid in EXPECTED_INJECTED_IDS:
        db_rest = db_session.get(Restaurant, rid)
        assert db_rest is not None
        assert db_rest.description == raw_restaurants[rid]["description"]

    # intents.json is never seeded into any table.
    table_names = set(inspect(db_session.get_bind()).get_table_names())
    assert "intents" not in table_names
    assert "sample_intents" not in table_names


def test_user_isolation_and_schema_constraints(db_session: Session, dataset_dir: Path) -> None:
    """Verify key CHECK, UNIQUE, partial UNIQUE, and FK constraints work as designed."""
    seed_database(db_session, dataset_dir=dataset_dir)
    user = _create_user(db_session, email="alice@example.com")
    addr = _create_address(db_session, user, is_default=True)

    # Only one default address per user (partial unique index).
    with pytest.raises(IntegrityError):
        _create_address(db_session, user, is_default=True)
    db_session.rollback()

    # Invalid diet rejected by CHECK constraint.
    bad_user = User(
        email="bad@example.com",
        password_hash="hash",
        full_name="Bad",
        diet="vegan",
        allergens=[],
        city="Delhi",
    )
    db_session.add(bad_user)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Invalid spice_level rejected by CHECK constraint.
    bad_dish = Dish(
        id="D9999",
        restaurant_id="R001",
        name="Too Spicy",
        veg_type="veg",
        jain_friendly=False,
        spice_level=6,
        allergens=[],
        price=100,
        prep_minutes=10,
        rating=Decimal("4.0"),
    )
    db_session.add(bad_dish)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Cart uniqueness per user + cart item uniqueness + quantity range.
    cart = Cart(user_id=user.id, restaurant_id="R001", version=1)
    db_session.add(cart)
    db_session.commit()

    second_cart = Cart(user_id=user.id, restaurant_id="R001", version=1)
    db_session.add(second_cart)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    item1 = CartItem(cart_id=cart.id, dish_id="D0001", quantity=2)
    db_session.add(item1)
    db_session.commit()

    dup_item = CartItem(cart_id=cart.id, dish_id="D0001", quantity=1)
    db_session.add(dup_item)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    bad_qty = CartItem(cart_id=cart.id, dish_id="D0002", quantity=51)
    db_session.add(bad_qty)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Full order_preview -> order -> order_items -> order_events chain + single-use UNIQUE(preview_id).
    now = datetime.now(timezone.utc)
    preview = OrderPreview(
        token_hash="a" * 64,
        user_id=user.id,
        restaurant_id="R001",
        address_id=addr.id,
        cart_version=1,
        cart_hash="b" * 64,
        snapshot_json={"items": [{"dish_id": "D0001", "qty": 2}]},
        subtotal=686,
        delivery_fee=35,
        simulated_charge=34,
        total_amount=755,
        eta_minutes=25,
        requires_high_value_ack=False,
        expires_at=now + timedelta(minutes=10),
    )
    db_session.add(preview)
    db_session.commit()

    order = Order(
        order_number="TWG-20261223-0001",
        user_id=user.id,
        restaurant_id="R001",
        address_id=addr.id,
        delivery_address_snapshot={"label": "Home", "city": "Bengaluru"},
        preview_id=preview.id,
        status="PLACED",
        subtotal=686,
        delivery_fee=35,
        simulated_charge=34,
        total_amount=755,
        eta_minutes=25,
    )
    db_session.add(order)
    db_session.commit()

    # Reusing the same preview_id for a second order is blocked at the DB level.
    replay_order = Order(
        order_number="TWG-20261223-0002",
        user_id=user.id,
        restaurant_id="R001",
        address_id=addr.id,
        delivery_address_snapshot={"label": "Home", "city": "Bengaluru"},
        preview_id=preview.id,
        status="PLACED",
        subtotal=686,
        delivery_fee=35,
        simulated_charge=34,
        total_amount=755,
        eta_minutes=25,
    )
    db_session.add(replay_order)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Order item line_total check constraint.
    order_item = OrderItem(
        order_id=order.id,
        dish_id="D0001",
        dish_name_snapshot="Mysore Masala Dosa",
        unit_price=343,
        quantity=2,
        line_total=686,
    )
    event = OrderEvent(order_id=order.id, status="PLACED", note="Created")
    conv = Conversation(user_id=user.id, title="Lunch")
    db_session.add_all([order_item, event, conv])
    db_session.commit()

    msg = Message(conversation_id=conv.id, role="user", content="veg lunch")
    revoked = AuthTokenRevoked(
        jti=uuid.uuid4(),
        user_id=user.id,
        expires_at=now + timedelta(hours=24),
    )
    db_session.add_all([msg, revoked])
    db_session.commit()

    bad_line_total = OrderItem(
        order_id=order.id,
        dish_id="D0002",
        dish_name_snapshot="Chettinad Chicken",
        unit_price=286,
        quantity=2,
        line_total=500,
    )
    db_session.add(bad_line_total)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_seed_preserves_allergen_and_diet_facts(db_session: Session, dataset_dir: Path) -> None:
    """Confirm key dietary/allergen dataset facts survive DB round-trip intact."""
    seed_database(db_session, dataset_dir=dataset_dir)

    # Chocolate Brownie must remain veg_type='egg' with 'egg' allergen.
    brownie = db_session.scalar(select(Dish).where(Dish.name == "Chocolate Brownie").limit(1))
    assert brownie is not None
    assert brownie.veg_type == "egg"
    assert "egg" in brownie.allergens

    # Rava Upma D0003 has both gluten and tree_nut allergens and jain_friendly=True.
    d0003 = db_session.get(Dish, "D0003")
    assert d0003 is not None
    assert d0003.jain_friendly is True
    assert set(d0003.allergens) == {"gluten", "tree_nut"}

    # No dish has jain_friendly=True with veg_type != 'veg'.
    bad_jain = db_session.scalar(
        select(func.count())
        .select_from(Dish)
        .where(Dish.jain_friendly.is_(True), Dish.veg_type != "veg")
    )
    assert bad_jain == 0


def test_postgres_offline_migration_sql_contains_native_features(migrated_engine: Engine) -> None:
    """Ensure offline SQL generation for PostgreSQL includes TEXT[], JSONB, GIN, and simulated_charge."""
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    cfg = make_alembic_config("postgresql+psycopg://user:pass@localhost:5432/postgres")
    with redirect_stdout(buf):
        command.upgrade(cfg, "head", sql=True)

    sql = buf.getvalue()
    assert "TEXT[]" in sql
    assert "JSONB" in sql
    assert "USING gin (allergens)" in sql
    assert "simulated_charge" in sql
    assert "uq_user_addresses_single_default" in sql
    assert "uq_orders_preview_id" in sql
    assert "ck_dishes_spice_level_range" in sql
    assert "BETWEEN 0 AND 5" in sql
    assert migrated_engine.dialect.name == "sqlite"
