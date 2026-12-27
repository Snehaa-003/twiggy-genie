"""Integration tests for G2 (Order-History Preference Memory) and G3 (Live Order SSE).

Uses isolated SQLite DB + ScriptedGeminiClient (zero live Supabase writes,
zero real orders, zero Gemini API quota consumed).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from app.agent.gemini_client import ModelTurnResult
from app.agent.orchestrator import set_llm_client_override
from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.models import Dish, Order, OrderEvent, Restaurant, User
from app.main import create_app
from app.mcp_server.context import configure_mcp_dependencies, reset_mcp_dependencies
from app.seed.seed_dataset import seed_database
from app.services.lifecycle import advance_order_lifecycle
from app.services.preference_memory import build_preference_memory, format_memory_for_prompt


class ScriptedGeminiClient:
    def __init__(self, turns: list[ModelTurnResult]):
        self.model_name = "gemini-mock-g2g3"
        self._turns = list(turns)
        self.calls: list[dict[str, Any]] = []

    async def generate(self, *, system_instruction: str, contents: list[Any], function_declarations: list[Any]):
        self.calls.append({"system_instruction": system_instruction})
        if not self._turns:
            return ModelTurnResult(text="Done.")
        return self._turns.pop(0)


@pytest.fixture()
def g2g3_settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret="g2g3-test-secret-key-at-least-32-bytes",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=200,
        enforce_open_hours_clock=False,
        gemini_api_key="fake-g2g3-test-key",
        gemini_model="gemini-3.5-flash-lite",
        confirmation_encryption_key=Fernet.generate_key().decode(),
        lifecycle_speed_multiplier=1,
    )


@pytest.fixture()
def app_client(
    migrated_engine: Engine,
    dataset_dir: Path,
    g2g3_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
):
    eval_rate_limiter.reset()
    session_factory = sessionmaker(bind=migrated_engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        seed_database(db, dataset_dir=dataset_dir)

    from app.services.user_service import authenticate_token as orig_auth

    monkeypatch.setattr("app.core.security.get_settings", lambda: g2g3_settings)
    monkeypatch.setattr(
        "app.services.user_service.create_access_token",
        lambda uid, *, scope="user", settings=None: create_access_token(
            uid, scope=scope, settings=settings or g2g3_settings
        ),
    )
    monkeypatch.setattr(
        "app.services.user_service.authenticate_token",
        lambda session, token, *, settings=None: orig_auth(
            session, token, settings=settings or g2g3_settings
        ),
    )
    configure_mcp_dependencies(
        session_factory_provider=lambda: session_factory,
        settings_provider=lambda: g2g3_settings,
    )
    app = create_app()

    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: g2g3_settings

    try:
        with TestClient(app) as client:
            client._session_factory = session_factory  # type: ignore[attr-defined]
            yield client
    finally:
        set_llm_client_override(None)
        reset_mcp_dependencies()


def _mint(client: TestClient, **profile) -> tuple[dict[str, str], str]:
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru"}
    body.update(profile)
    res = client.post("/api/eval/token", json=body)
    assert res.status_code == 201, res.text
    d = res.json()
    return {"Authorization": f"Bearer {d['token']}"}, d["user_id"]


def _place_test_order(client: TestClient, headers: dict[str, str], dish_id: str, qty: int = 1) -> dict[str, Any]:
    client.delete("/api/cart", headers=headers)
    add = client.post("/api/cart/items", json={"dish_id": dish_id, "quantity": qty}, headers=headers)
    assert add.status_code == 201, add.text
    prev = client.post("/api/orders/preview", json={}, headers=headers)
    assert prev.status_code == 201, prev.text
    pv = prev.json()
    placed = client.post(
        "/api/orders/place",
        json={
            "confirmation_id": pv["confirmation_id"],
            "confirm_high_value": bool(pv.get("requires_high_value_ack")),
        },
        headers=headers,
    )
    assert placed.status_code == 201, placed.text
    return placed.json()


def _mark_delivered(session_factory, order_id: str, *, minutes_ago: int = 120) -> None:
    with session_factory() as db:
        order = db.get(Order, uuid.UUID(order_id))
        assert order is not None
        new_placed_at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        order.placed_at = new_placed_at
        placed_ev = db.scalar(
            select(OrderEvent).where(OrderEvent.order_id == order.id, OrderEvent.status == "PLACED")
        )
        if placed_ev is not None:
            placed_ev.created_at = new_placed_at
        db.commit()
        advance_order_lifecycle(db, order)
        db.refresh(order)
        assert order.status == "DELIVERED"


def _parse_order_sse(raw: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_id = None
        ev_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            if line.startswith("id: "):
                ev_id = line.removeprefix("id: ").strip()
            elif line.startswith("event: "):
                ev_name = line.removeprefix("event: ").strip()
            elif line.startswith("data: "):
                data_lines.append(line.removeprefix("data: ").strip())
        if data_lines:
            frames.append({"id": ev_id, "event": ev_name, "data": json.loads("\n".join(data_lines))})
    return frames


def test_g2_empty_and_non_delivered_history_ignored(app_client: TestClient) -> None:
    headers, uid = _mint(app_client, diet="veg", city="Bengaluru")
    sf = app_client._session_factory  # type: ignore[attr-defined]

    # 1. Brand-new user has zero completed orders.
    with sf() as db:
        user = db.get(User, uuid.UUID(uid))
        assert user is not None
        mem = build_preference_memory(db, user)
        assert mem.completed_order_count == 0
        assert mem.top_restaurants == []
        assert mem.top_dishes == []
        assert mem.spice_preference_avg is None
        assert mem.spending_range is None
        assert "No completed (DELIVERED) order history" in format_memory_for_prompt(mem)

    # 2. Active (PLACED) and CANCELLED orders MUST NOT be treated as completed history.
    o_active = _place_test_order(app_client, headers, "D0001", qty=1)
    assert o_active["status"] == "PLACED"
    o_cancel = _place_test_order(app_client, headers, "D0001", qty=1)
    cancel_res = app_client.post(f"/api/orders/{o_cancel['order_id']}/cancel", headers=headers)
    assert cancel_res.status_code == 200 and cancel_res.json()["status"] == "CANCELLED"

    with sf() as db:
        user = db.get(User, uuid.UUID(uid))
        assert user is not None
        mem = build_preference_memory(db, user)
        assert mem.completed_order_count == 0
        assert mem.last_order is None


def test_g2_aggregations_isolation_profile_safety_and_closed_restaurant(app_client: TestClient) -> None:
    sf = app_client._session_factory  # type: ignore[attr-defined]
    alice_h, alice_uid = _mint(app_client, diet="nonveg", allergens=[], city="Bengaluru")
    bob_h, bob_uid = _mint(app_client, diet="veg", allergens=[], city="Bengaluru")

    with sf() as db:
        # Pick 1 veg dish and 1 nonveg dish from open restaurant R001.
        r1_veg = db.scalar(
            select(Dish).where(Dish.restaurant_id == "R001", Dish.veg_type == "veg").limit(1)
        )
        r1_nv = db.scalar(
            select(Dish).where(Dish.restaurant_id == "R001", Dish.veg_type == "nonveg").limit(1)
        )
        r1 = db.get(Restaurant, "R001")
        assert r1_veg is not None and r1_nv is not None and r1 is not None
        r1_name = r1.name
        r1_veg_id, r1_nv_id = r1_veg.id, r1_nv.id

    # Alice places 2 completed orders: 2x r1_veg and 1x r1_nv.
    o1 = _place_test_order(app_client, alice_h, r1_veg_id, qty=2)
    _mark_delivered(sf, o1["order_id"], minutes_ago=180)
    o2 = _place_test_order(app_client, alice_h, r1_nv_id, qty=1)
    _mark_delivered(sf, o2["order_id"], minutes_ago=90)

    # Bob's completed order memory must stay completely isolated from Alice's!
    with sf() as db:
        bob = db.get(User, uuid.UUID(bob_uid))
        assert bob is not None
        assert build_preference_memory(db, bob).completed_order_count == 0

    with sf() as db:
        alice = db.get(User, uuid.UUID(alice_uid))
        assert alice is not None
        mem = build_preference_memory(db, alice)
        assert mem.completed_order_count == 2
        assert mem.top_restaurants[0].restaurant_id == "R001"
        assert mem.top_restaurants[0].order_count == 2
        assert mem.top_dishes[0].dish_id == r1_veg_id
        assert mem.top_dishes[0].total_quantity == 2
        assert mem.spice_preference_avg is not None
        assert mem.spice_preference_label is not None
        assert mem.spending_range is not None
        assert mem.spending_range.min_total <= mem.spending_range.avg_total <= mem.spending_range.max_total
        assert mem.last_order is not None and mem.last_order.order_number == o2["order_number"]

    # Now Alice switches to vegetarian -> remembered nonveg dish MUST be flagged BLOCKED!
    upd = app_client.patch("/api/profile", json={"diet": "veg"}, headers=alice_h)
    assert upd.status_code == 200
    with sf() as db:
        alice = db.get(User, uuid.UUID(alice_uid))
        assert alice is not None
        mem_after = build_preference_memory(db, alice)
        nv_pref = next(d for d in mem_after.top_dishes if d.dish_id == r1_nv_id)
        assert nv_pref.is_safe_for_current_profile is False
        assert any("veg_only_excludes_nonveg" in r for r in nv_pref.blocked_reasons)
        prompt_text = format_memory_for_prompt(mem_after)
        assert "BLOCKED under current profile" in prompt_text
        assert r1_name in prompt_text

    # Simulate restaurant closing after order -> memory flags it as currently closed.
    with sf() as db:
        rest = db.get(Restaurant, "R001")
        assert rest is not None
        rest.is_open = False
        db.commit()
        alice = db.get(User, uuid.UUID(alice_uid))
        assert alice is not None
        mem_closed = build_preference_memory(db, alice)
        assert mem_closed.top_restaurants[0].is_open is False
        assert "currently closed" in format_memory_for_prompt(mem_closed)

    # Restore open state cleanly (temp SQLite DB anyway).
    with sf() as db:
        rest = db.get(Restaurant, "R001")
        assert rest is not None
        rest.is_open = True
        db.commit()


def test_g2_agent_receives_memory_without_auto_adding_to_cart(app_client: TestClient) -> None:
    sf = app_client._session_factory  # type: ignore[attr-defined]
    headers, _uid = _mint(app_client, diet="veg", city="Bengaluru")
    o1 = _place_test_order(app_client, headers, "D0001", qty=2)
    _mark_delivered(sf, o1["order_id"], minutes_ago=120)

    mock = ScriptedGeminiClient(
        [ModelTurnResult(text="Your usual is from R001 (D0001). Would you like me to check the menu or find something milder?")]
    )
    set_llm_client_override(mock)

    r = app_client.post("/api/chat", json={"message": "Give me my usual but less spicy"}, headers=headers)
    assert r.status_code == 200
    sys_prompt = mock.calls[0]["system_instruction"]
    assert "COMPLETED ORDER HISTORY" in sys_prompt
    assert "D0001" in sys_prompt
    assert "R001" in sys_prompt
    # Cart must stay completely empty (no auto-add!).
    assert app_client.get("/api/cart", headers=headers).json()["is_empty"] is True


def test_g3_sse_auth_isolation_full_lifecycle_reconnect_and_cancelled(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.api.orders as orders_api

    monkeypatch.setattr(orders_api, "_ORDER_STREAM_POLL_SECONDS", 0.01)
    sf = app_client._session_factory  # type: ignore[attr-defined]
    alice_h, _ = _mint(app_client, diet="veg", city="Bengaluru")
    bob_h, _ = _mint(app_client, diet="veg", city="Bengaluru")

    o1 = _place_test_order(app_client, alice_h, "D0001", qty=1)
    oid = o1["order_id"]

    # 1. Unauthenticated -> 401; Cross-user / unknown -> 404.
    assert app_client.get(f"/api/orders/{oid}/events/stream").status_code == 401
    assert app_client.get(f"/api/orders/{oid}/events/stream", headers=bob_h).status_code == 404
    assert app_client.get(f"/api/orders/{o1['order_number']}/events/stream", headers=bob_h).status_code == 404
    assert app_client.get(f"/api/orders/{uuid.uuid4()}/events/stream", headers=alice_h).status_code == 404

    # 2. Advance order through full lifecycle and stream ALL 5 real events + stream_end.
    _mark_delivered(sf, oid, minutes_ago=120)
    with app_client.stream("GET", f"/api/orders/{oid}/events/stream", headers=alice_h) as resp:
        assert resp.status_code == 200
        raw_full = resp.read().decode("utf-8")

    frames = _parse_order_sse(raw_full)
    status_frames = [f for f in frames if f["event"] == "order_status"]
    end_frames = [f for f in frames if f["event"] == "stream_end"]
    assert [f["data"]["status"] for f in status_frames] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    assert status_frames[-1]["data"]["is_terminal"] is True
    assert len({f["data"]["event_id"] for f in status_frames}) == 5  # zero duplicates!
    assert len(end_frames) == 1 and end_frames[0]["data"]["reason"] == "terminal_status"

    # 3. Reconnect recovery via Last-Event-ID (skip PLACED & ACCEPTED -> receive ONLY remaining 3).
    accepted_event_id = status_frames[1]["data"]["event_id"]
    with app_client.stream(
        "GET",
        f"/api/orders/{oid}/events/stream",
        headers={**alice_h, "Last-Event-ID": accepted_event_id},
    ) as resp_rec:
        assert resp_rec.status_code == 200
        rec_frames = _parse_order_sse(resp_rec.read().decode("utf-8"))
    rec_statuses = [f["data"]["status"] for f in rec_frames if f["event"] == "order_status"]
    assert rec_statuses == ["PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]

    # 4. Reconnect recovery via query param after_event_id (after DELIVERED -> 0 duplicates, immediate stream_end).
    delivered_event_id = status_frames[-1]["data"]["event_id"]
    with app_client.stream(
        "GET",
        f"/api/orders/{oid}/events/stream?after_event_id={delivered_event_id}",
        headers=alice_h,
    ) as resp_done:
        assert resp_done.status_code == 200
        done_frames = _parse_order_sse(resp_done.read().decode("utf-8"))
    assert [f for f in done_frames if f["event"] == "order_status"] == []
    assert any(f["event"] == "stream_end" and f["data"]["status"] == "DELIVERED" for f in done_frames)

    # 5. Cancelled order terminates cleanly with PLACED + CANCELLED only (no fabricated milestones).
    o2 = _place_test_order(app_client, alice_h, "D0001", qty=1)
    c_res = app_client.post(f"/api/orders/{o2['order_id']}/cancel", json={"reason": "test"}, headers=alice_h)
    assert c_res.status_code == 200
    with app_client.stream("GET", f"/api/orders/{o2['order_id']}/events/stream", headers=alice_h) as resp_c:
        assert resp_c.status_code == 200
        c_frames = _parse_order_sse(resp_c.read().decode("utf-8"))
    c_statuses = [f["data"]["status"] for f in c_frames if f["event"] == "order_status"]
    assert c_statuses == ["PLACED", "CANCELLED"]
    assert c_frames[-1]["event"] == "stream_end" and c_frames[-1]["data"]["status"] == "CANCELLED"
