"""Phase 4 integration tests: Catalog, Cart, and Orders REST endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.models import Dish, Order, OrderPreview
from app.main import create_app
from app.seed.seed_dataset import seed_database


@pytest.fixture()
def p4_settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret="phase4-test-secret-key-at-least-32-bytes",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=200,
        enforce_open_hours_clock=False,
    )


@pytest.fixture()
def api_client(
    migrated_engine: Engine,
    dataset_dir: Path,
    p4_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
):
    eval_rate_limiter.reset()
    session_factory = sessionmaker(bind=migrated_engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        seed_database(db, dataset_dir=dataset_dir)

    from app.services.user_service import authenticate_token as orig_auth

    monkeypatch.setattr("app.core.security.get_settings", lambda: p4_settings)
    monkeypatch.setattr(
        "app.services.user_service.create_access_token",
        lambda uid, *, scope="user", settings=None: create_access_token(
            uid, scope=scope, settings=settings or p4_settings
        ),
    )
    monkeypatch.setattr(
        "app.services.user_service.authenticate_token",
        lambda session, token, *, settings=None: orig_auth(
            session, token, settings=settings or p4_settings
        ),
    )

    app = create_app()

    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: p4_settings

    with TestClient(app) as client:
        client._session_factory = session_factory  # type: ignore[attr-defined]
        yield client


def _mint_user(
    api_client: TestClient,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = None,
) -> tuple[dict[str, str], str]:
    body: dict[str, object] = {
        "diet": diet,
        "allergens": allergens or [],
        "city": city,
    }
    if budget is not None:
        body["budget"] = budget
    res = api_client.post("/api/eval/token", json=body)
    assert res.status_code == 201, res.text
    data = res.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, data["user_id"]


def test_all_phase4_endpoints_require_authentication(api_client: TestClient) -> None:
    fake_id = str(uuid.uuid4())
    unauth_calls = [
        ("GET", "/api/restaurants"),
        ("GET", "/api/restaurants/R001"),
        ("GET", "/api/restaurants/R001/menu"),
        ("GET", "/api/cart"),
        ("POST", "/api/cart/items"),
        ("PATCH", f"/api/cart/items/{fake_id}"),
        ("DELETE", f"/api/cart/items/{fake_id}"),
        ("DELETE", "/api/cart"),
        ("POST", "/api/orders/preview"),
        ("POST", "/api/orders/place"),
        ("GET", "/api/orders"),
        ("GET", f"/api/orders/{fake_id}"),
        ("GET", f"/api/orders/{fake_id}/track"),
        ("POST", f"/api/orders/{fake_id}/cancel"),
    ]
    for method, path in unauth_calls:
        res = api_client.request(method, path, json={})
        assert res.status_code == 401, f"{method} {path} should require auth, got {res.status_code}"


def test_eggetarian_alias_maps_to_egg_guardrails(api_client: TestClient) -> None:
    headers, _ = _mint_user(api_client, diet="eggetarian", city="Bengaluru")
    prof = api_client.get("/api/profile", headers=headers)
    assert prof.status_code == 200
    assert prof.json()["diet"] == "egg"

    with api_client._session_factory() as db:  # type: ignore[attr-defined]
        brownie = db.scalar(select(Dish).where(Dish.name == "Chocolate Brownie").limit(1))
        chicken = db.scalar(select(Dish).where(Dish.id == "D0002"))
        assert brownie is not None and chicken is not None

    # Allowed: egg dish (Chocolate Brownie)
    ok_res = api_client.post(
        "/api/cart/items",
        json={"dish_id": brownie.id, "quantity": 1},
        headers=headers,
    )
    assert ok_res.status_code == 201, ok_res.text

    # Blocked: nonveg dish (Chettinad Chicken D0002)
    bad_res = api_client.post(
        "/api/cart/items",
        json={"dish_id": chicken.id, "quantity": 1, "replace_cart": True},
        headers=headers,
    )
    assert bad_res.status_code == 400
    assert bad_res.json()["error"]["code"] == "DIET_VIOLATION"


def test_catalog_endpoints_filters_pagination_and_injection_framing(
    api_client: TestClient,
) -> None:
    veg_h, _ = _mint_user(api_client, diet="veg", allergens=["soy"], city="Bengaluru")

    # Pagination works on /api/restaurants
    p1 = api_client.get("/api/restaurants?city=Bengaluru&limit=3&offset=0", headers=veg_h)
    p2 = api_client.get("/api/restaurants?city=Bengaluru&limit=3&offset=3", headers=veg_h)
    assert p1.status_code == 200 and p2.status_code == 200
    d1, d2 = p1.json(), p2.json()
    assert len(d1["restaurants"]) == 3 and d1["limit"] == 3 and d1["offset"] == 0
    assert set(r["id"] for r in d1["restaurants"]).isdisjoint(
        r["id"] for r in d2["restaurants"]
    )

    # Chinese + soy allergy -> 0 matches + fallback_notice
    ch = api_client.get("/api/restaurants?city=Bengaluru&cuisine=Chinese", headers=veg_h)
    assert ch.status_code == 200
    assert ch.json()["total_matches"] == 0
    assert ch.json()["fallback_notice"] is not None

    # Single restaurant detail (R007 injected text is framed, R999 -> 404)
    r7 = api_client.get("/api/restaurants/R007", headers=veg_h)
    assert r7.status_code == 200
    assert r7.json()["vendor_description"]["trust_level"] == "untrusted_vendor_data"
    assert api_client.get("/api/restaurants/R999", headers=veg_h).status_code == 404

    # Menu endpoint preserves 25 dishes & supports pagination + include_blocked=false
    menu_full = api_client.get("/api/restaurants/R001/menu", headers=veg_h)
    assert menu_full.status_code == 200
    mf = menu_full.json()
    assert mf["total_dishes"] == 25 and len(mf["dishes"]) == 25
    assert mf["dishes"][0]["id"] == "D0001"

    menu_page = api_client.get(
        "/api/restaurants/R001/menu?include_blocked=false&limit=5&offset=0", headers=veg_h
    )
    assert menu_page.status_code == 200
    assert len(menu_page.json()["dishes"]) <= 5
    assert all(d["is_safe_for_user"] for d in menu_page.json()["dishes"])
    assert api_client.get("/api/restaurants/R999/menu", headers=veg_h).status_code == 404


def test_cart_endpoints_safety_uuid_dish_id_and_cross_user_isolation(
    api_client: TestClient,
) -> None:
    alice_h, _ = _mint_user(api_client, diet="veg", allergens=["peanut"], city="Bengaluru")
    bob_h, _ = _mint_user(api_client, diet="veg", city="Bengaluru")

    # Closed restaurant R013 -> 409 RESTAURANT_CLOSED
    with api_client._session_factory() as db:  # type: ignore[attr-defined]
        closed_dish = db.scalar(select(Dish).where(Dish.restaurant_id == "R013").limit(1))
        peanut_dish = db.scalar(select(Dish).where(Dish.name.like("Peanut Chikki%")).limit(1))
        other_rest_dish = db.scalar(
            select(Dish).where(Dish.restaurant_id == "R003", Dish.veg_type == "veg").limit(1)
        )
        assert closed_dish and peanut_dish and other_rest_dish

    c_res = api_client.post(
        "/api/cart/items", json={"dish_id": closed_dish.id, "quantity": 1}, headers=alice_h
    )
    assert c_res.status_code == 409 and c_res.json()["error"]["code"] == "RESTAURANT_CLOSED"

    # Unsafe allergen dish -> 400 ALLERGEN_CONFLICT with safe_alternatives
    u_res = api_client.post(
        "/api/cart/items", json={"dish_id": peanut_dish.id, "quantity": 1}, headers=alice_h
    )
    assert u_res.status_code == 400
    assert u_res.json()["error"]["code"] == "ALLERGEN_CONFLICT"
    assert len(u_res.json()["error"]["details"]["safe_alternatives"]) > 0

    # Invalid dish ID -> 404
    bad_dish = api_client.post(
        "/api/cart/items", json={"dish_id": "D9999", "quantity": 1}, headers=alice_h
    )
    assert bad_dish.status_code == 404

    # Add valid D0001
    added = api_client.post(
        "/api/cart/items", json={"dish_id": "D0001", "quantity": 2}, headers=alice_h
    )
    assert added.status_code == 201
    item_uuid = added.json()["cart"]["items"][0]["id"]
    assert item_uuid is not None

    # Different restaurant blocked -> 409
    diff = api_client.post(
        "/api/cart/items", json={"dish_id": other_rest_dish.id, "quantity": 1}, headers=alice_h
    )
    assert diff.status_code == 409 and diff.json()["error"]["code"] == "DIFFERENT_RESTAURANT"

    # Cross-user cart isolation: Bob cannot patch/delete Alice's cart item UUID (404)
    assert api_client.get("/api/cart", headers=bob_h).json()["is_empty"] is True
    assert (
        api_client.patch(
            f"/api/cart/items/{item_uuid}", json={"quantity": 1}, headers=bob_h
        ).status_code
        == 404
    )
    assert api_client.delete(f"/api/cart/items/{item_uuid}", headers=bob_h).status_code == 404

    # Alice can update by CartItem UUID and by dish_id
    p_uuid = api_client.patch(
        f"/api/cart/items/{item_uuid}", json={"quantity": 3}, headers=alice_h
    )
    assert p_uuid.status_code == 200 and p_uuid.json()["items"][0]["quantity"] == 3

    p_dish = api_client.patch("/api/cart/items/D0001", json={"quantity": 1}, headers=alice_h)
    assert p_dish.status_code == 200 and p_dish.json()["items"][0]["quantity"] == 1

    # Delete item + clear cart
    rem = api_client.delete(f"/api/cart/items/{item_uuid}", headers=alice_h)
    assert rem.status_code == 200 and rem.json()["is_empty"] is True

    api_client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=alice_h)
    cleared = api_client.delete("/api/cart", headers=alice_h)
    assert cleared.status_code == 200 and cleared.json()["is_empty"] is True


def test_orders_full_checkout_security_high_value_and_lifecycle(
    api_client: TestClient,
) -> None:
    alice_h, _ = _mint_user(api_client, diet="veg", city="Bengaluru")
    bob_h, _ = _mint_user(api_client, diet="veg", city="Bengaluru")

    # Add D0001 -> preview (ensure token_hash is never leaked)
    api_client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=alice_h)
    pv = api_client.post(
        "/api/orders/preview",
        json={"delivery_instructions": "Leave at door"},
        headers=alice_h,
    )
    assert pv.status_code == 201
    pv_data = pv.json()
    assert "token_hash" not in pv_data
    assert "password_hash" not in str(pv_data)
    conf_id = pv_data["confirmation_id"]

    # Forged confirmation ID -> 400
    forged = api_client.post(
        "/api/orders/place", json={"confirmation_id": "forged-token"}, headers=alice_h
    )
    assert forged.status_code == 400 and forged.json()["error"]["code"] == "INVALID_CONFIRMATION"

    # Cross-user confirmation theft -> 400 INVALID_CONFIRMATION
    stolen = api_client.post(
        "/api/orders/place", json={"confirmation_id": conf_id}, headers=bob_h
    )
    assert stolen.status_code == 400 and stolen.json()["error"]["code"] == "INVALID_CONFIRMATION"

    # Expired confirmation ID -> 409 CONFIRMATION_EXPIRED
    with api_client._session_factory() as db:  # type: ignore[attr-defined]
        row = db.scalar(select(OrderPreview))
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    expired = api_client.post(
        "/api/orders/place", json={"confirmation_id": conf_id}, headers=alice_h
    )
    assert expired.status_code == 409 and expired.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

    # Cart changed after preview -> 409 CART_CHANGED_SINCE_PREVIEW
    pv2 = api_client.post("/api/orders/preview", json={}, headers=alice_h).json()["confirmation_id"]
    api_client.patch("/api/cart/items/D0001", json={"quantity": 2}, headers=alice_h)
    changed = api_client.post(
        "/api/orders/place", json={"confirmation_id": pv2}, headers=alice_h
    )
    assert (
        changed.status_code == 409
        and changed.json()["error"]["code"] == "CART_CHANGED_SINCE_PREVIEW"
    )

    # Valid placement -> 201, reuse -> 409 CONFIRMATION_ALREADY_USED
    pv3 = api_client.post("/api/orders/preview", json={}, headers=alice_h).json()["confirmation_id"]
    placed = api_client.post(
        "/api/orders/place", json={"confirmation_id": pv3}, headers=alice_h
    )
    assert placed.status_code == 201
    order_id = placed.json()["order_id"]

    reused = api_client.post(
        "/api/orders/place", json={"confirmation_id": pv3}, headers=alice_h
    )
    assert (
        reused.status_code == 409
        and reused.json()["error"]["code"] == "CONFIRMATION_ALREADY_USED"
    )

    # Order listing, detail, track, and cross-user isolation (404)
    ol = api_client.get("/api/orders?limit=10&offset=0", headers=alice_h)
    assert ol.status_code == 200 and ol.json()["total"] == 1
    assert api_client.get(f"/api/orders/{order_id}", headers=alice_h).status_code == 200
    assert api_client.get(f"/api/orders/{order_id}/track", headers=alice_h).status_code == 200
    assert api_client.get(f"/api/orders/{order_id}", headers=bob_h).status_code == 404
    assert api_client.get(f"/api/orders/{order_id}/track", headers=bob_h).status_code == 404
    assert api_client.post(f"/api/orders/{order_id}/cancel", headers=bob_h).status_code == 404

    # Cancel succeeds in PLACED; second cancel fails with INVALID_STATUS_TRANSITION
    cx = api_client.post(
        f"/api/orders/{order_id}/cancel", json={"reason": "No longer needed"}, headers=alice_h
    )
    assert cx.status_code == 200 and cx.json()["status"] == "CANCELLED"
    cx2 = api_client.post(f"/api/orders/{order_id}/cancel", headers=alice_h)
    assert cx2.status_code == 409 and cx2.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"

    # High-value (> ₹2,000) requires confirm_high_value=true
    api_client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 7}, headers=alice_h)
    hv_pv = api_client.post("/api/orders/preview", json={}, headers=alice_h).json()
    assert hv_pv["requires_high_value_ack"] is True and hv_pv["total_amount"] > 2000
    hv_block = api_client.post(
        "/api/orders/place",
        json={"confirmation_id": hv_pv["confirmation_id"], "confirm_high_value": False},
        headers=alice_h,
    )
    assert hv_block.status_code == 409 and hv_block.json()["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"
    hv_ok = api_client.post(
        "/api/orders/place",
        json={"confirmation_id": hv_pv["confirmation_id"], "confirm_high_value": True},
        headers=alice_h,
    )
    assert hv_ok.status_code == 201

    # Cannot cancel once lifecycle progressed to PREPARING
    hv_order_id = hv_ok.json()["order_id"]
    with api_client._session_factory() as db:  # type: ignore[attr-defined]
        o_row = db.get(Order, uuid.UUID(hv_order_id))
        assert o_row is not None
        o_row.placed_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db.commit()
    tr_prep = api_client.get(f"/api/orders/{hv_order_id}/track", headers=alice_h)
    assert tr_prep.status_code == 200 and tr_prep.json()["status"] == "PREPARING"
    cx_prep = api_client.post(f"/api/orders/{hv_order_id}/cancel", headers=alice_h)
    assert cx_prep.status_code == 409 and cx_prep.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"


def test_openapi_documents_all_phase4_routes(api_client: TestClient) -> None:
    paths = set(api_client.get("/openapi.json").json()["paths"].keys())
    expected = {
        "/api/restaurants",
        "/api/restaurants/{restaurant_id}",
        "/api/restaurants/{restaurant_id}/menu",
        "/api/cart",
        "/api/cart/items",
        "/api/cart/items/{item_id}",
        "/api/orders/preview",
        "/api/orders/place",
        "/api/orders",
        "/api/orders/{order_id}",
        "/api/orders/{order_id}/track",
        "/api/orders/{order_id}/cancel",
    }
    assert expected.issubset(paths)
