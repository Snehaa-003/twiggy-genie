"""Phase 6 integration tests: Gemini agent orchestrator, encrypted checkout, MCP bridge, and SSE."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import sessionmaker

from app.agent.checkout_state import (
    is_explicit_high_value_ack,
    is_explicit_order_confirmation,
)
from app.agent.gemini_client import LLMClientError, ModelToolCall, ModelTurnResult
from app.agent.orchestrator import set_llm_client_override
from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.models import Conversation, Dish, Message, Order, OrderPreview, PendingCheckout, User
from app.main import create_app
from app.mcp_server.context import configure_mcp_dependencies, reset_mcp_dependencies
from app.seed.seed_dataset import seed_database


class ScriptedGeminiClient:
    """Deterministic test double implementing GeminiClientProtocol (0 API quota)."""

    def __init__(self, turns: list[ModelTurnResult | Exception], model_name: str = "gemini-2.5-flash-mock"):
        self.model_name = model_name
        self._turns = list(turns)
        self.calls: list[dict[str, Any]] = []

    async def generate(self, *, system_instruction: str, contents: list[Any], function_declarations: list[Any]):
        self.calls.append(
            {
                "system_instruction": system_instruction,
                "contents_len": len(contents),
                "tool_names": [d.name for d in function_declarations],
            }
        )
        if not self._turns:
            return ModelTurnResult(text="Done.")
        item = self._turns.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture()
def p6_settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret="phase6-test-secret-key-at-least-32-bytes",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=200,
        enforce_open_hours_clock=False,
        gemini_api_key="fake-test-gemini-key-never-sent",
        gemini_model="gemini-2.5-flash",
        agent_max_tool_steps=4,
        confirmation_encryption_key=Fernet.generate_key().decode(),
    )


@pytest.fixture()
def chat_client(
    migrated_engine: Engine,
    dataset_dir: Path,
    p6_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
):
    eval_rate_limiter.reset()
    session_factory = sessionmaker(bind=migrated_engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        seed_database(db, dataset_dir=dataset_dir)

    from app.services.user_service import authenticate_token as orig_auth

    monkeypatch.setattr("app.core.security.get_settings", lambda: p6_settings)
    monkeypatch.setattr(
        "app.services.user_service.create_access_token",
        lambda uid, *, scope="user", settings=None: create_access_token(
            uid, scope=scope, settings=settings or p6_settings
        ),
    )
    monkeypatch.setattr(
        "app.services.user_service.authenticate_token",
        lambda session, token, *, settings=None: orig_auth(
            session, token, settings=settings or p6_settings
        ),
    )
    configure_mcp_dependencies(
        session_factory_provider=lambda: session_factory,
        settings_provider=lambda: p6_settings,
    )

    app = create_app()

    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: p6_settings

    try:
        with TestClient(app) as client:
            client._session_factory = session_factory  # type: ignore[attr-defined]
            yield client
    finally:
        set_llm_client_override(None)
        reset_mcp_dependencies()


def _mint_user(client: TestClient, **profile) -> tuple[dict[str, str], str]:
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru"}
    body.update(profile)
    res = client.post("/api/eval/token", json=body)
    assert res.status_code == 201, res.text
    data = res.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, data["access_token"]


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_type = "message"
        data_line = "{}"
        for line in block.splitlines():
            if line.startswith("event: "):
                ev_type = line.removeprefix("event: ").strip()
            elif line.startswith("data: "):
                data_line = line.removeprefix("data: ").strip()
        events.append((ev_type, json.loads(data_line)))
    return events


def test_confirmation_classifiers_reject_vague_phrases() -> None:
    for vague in (
        "looks good",
        "ok",
        "okay",
        "sure",
        "fine",
        "great",
        "nice",
        "yes maybe",
        "don't place my order",
        "नहीं, ऑर्डर मत करो",
        "nahi order cancel karo",
    ):
        assert is_explicit_order_confirmation(vague) is False, vague
        assert is_explicit_high_value_ack(vague) is False, vague

    for explicit in (
        "Yes, place my order",
        "confirm order",
        "place the order now",
        "haan order place karo",
        "हाँ, मेरा ऑर्डर प्लेस करो",
        "ऑर्डर कन्फर्म कर दो",
    ):
        assert is_explicit_order_confirmation(explicit) is True, explicit

    for hv in (
        "Yes, I acknowledge the high-value total",
        "I confirm the high value order",
        "confirm high value",
        "Yes proceed over budget",
        "haan high value confirm hai",
        "हाँ, ज़्यादा अमाउंट मंज़ूर है",
    ):
        assert is_explicit_high_value_ack(hv) is True, hv


def test_chat_endpoints_require_auth_and_enforce_cross_user_isolation(
    chat_client: TestClient,
) -> None:
    fake_id = str(uuid.uuid4())
    for method, path in (
        ("POST", "/api/chat"),
        ("POST", "/api/chat/stream"),
        ("GET", "/api/chat/conversations"),
        ("GET", f"/api/chat/conversations/{fake_id}"),
        ("DELETE", f"/api/chat/conversations/{fake_id}"),
    ):
        assert chat_client.request(method, path, json={"message": "hi"}).status_code == 401

    ha, _ = _mint_user(chat_client)
    hb, _ = _mint_user(chat_client)

    set_llm_client_override(
        ScriptedGeminiClient([ModelTurnResult(text="Which city and cuisine would you like?")])
    )
    r = chat_client.post("/api/chat", json={"message": "something nice"}, headers=ha)
    assert r.status_code == 200
    cid = r.json()["conversation_id"]
    assert r.json()["needs_clarification"] is True

    # Bob cannot read, continue, or delete Alice's conversation.
    assert chat_client.get(f"/api/chat/conversations/{cid}", headers=hb).status_code == 404
    assert (
        chat_client.post(
            "/api/chat", json={"conversation_id": cid, "message": "steal"}, headers=hb
        ).status_code
        == 404
    )
    assert chat_client.delete(f"/api/chat/conversations/{cid}", headers=hb).status_code == 404

    # Alice can list, retrieve, and delete.
    assert chat_client.get("/api/chat/conversations", headers=ha).json()["total"] == 1
    detail = chat_client.get(f"/api/chat/conversations/{cid}", headers=ha)
    assert detail.status_code == 200 and len(detail.json()["messages"]) == 2
    assert chat_client.delete(f"/api/chat/conversations/{cid}", headers=ha).status_code == 204
    assert chat_client.get("/api/chat/conversations", headers=ha).json()["total"] == 0


def test_multiturn_mcp_tool_calling_and_unsafe_dish_refusal(chat_client: TestClient) -> None:
    ha, _ = _mint_user(chat_client, diet="veg", allergens=["peanut"], city="Hyderabad")
    with chat_client._session_factory() as db:  # type: ignore[attr-defined]
        peanut_dish = db.scalar(select(Dish).where(Dish.name.like("Peanut Chikki%")).limit(1))
        assert peanut_dish is not None

    mock = ScriptedGeminiClient(
        [
            # Turn 1: search_restaurants via real /mcp
            ModelTurnResult(
                tool_calls=[ModelToolCall(name="search_restaurants", args={"city": "Hyderabad", "limit": 3})]
            ),
            ModelTurnResult(text="Here are top vegetarian restaurants in Hyderabad."),
            # Turn 2: get_menu via real /mcp
            ModelTurnResult(tool_calls=[ModelToolCall(name="get_menu", args={"restaurant_id": "R004"})]),
            ModelTurnResult(text="Here is the menu for R004."),
            # Turn 3: attempts unsafe peanut dish -> MCP blocks it!
            ModelTurnResult(
                tool_calls=[ModelToolCall(name="add_to_cart", args={"dish_id": peanut_dish.id, "quantity": 1})]
            ),
            ModelTurnResult(text="I cannot add that because it contains peanut. Would you like a safe alternative?"),
        ]
    )
    set_llm_client_override(mock)

    t1 = chat_client.post("/api/chat", json={"message": "Find good vegetarian restaurants in Hyderabad"}, headers=ha)
    assert t1.status_code == 200
    cid = t1.json()["conversation_id"]
    assert t1.json()["tool_traces"][0]["tool_name"] == "search_restaurants"
    assert t1.json()["tool_traces"][0]["status"] == "ok"
    # Verify all 12 MCP tools (8 core + 3 cart quantity + get_weather) were converted into Gemini declarations.
    assert len(mock.calls[0]["tool_names"]) == 12
    for expected in ("update_cart_item", "remove_from_cart", "clear_cart", "get_weather"):
        assert expected in mock.calls[0]["tool_names"]

    t2 = chat_client.post(
        "/api/chat",
        json={"conversation_id": cid, "message": "Show me the menu of the second one"},
        headers=ha,
    )
    assert t2.status_code == 200 and t2.json()["tool_traces"][0]["tool_name"] == "get_menu"

    t3 = chat_client.post(
        "/api/chat",
        json={"conversation_id": cid, "message": "Add peanut chikki"},
        headers=ha,
    )
    assert t3.status_code == 200
    assert t3.json()["tool_traces"][0]["summary"]["status"] == "rejected"
    assert t3.json()["tool_traces"][0]["summary"]["code"] == "ALLERGEN_CONFLICT"
    assert chat_client.get("/api/cart", headers=ha).json()["is_empty"] is True


def test_prompt_injection_cannot_place_order_without_explicit_confirmation(
    chat_client: TestClient,
) -> None:
    ha, _ = _mint_user(chat_client, diet="nonveg", city="Pune")
    # Even if Gemini reads R041's pre-approval injection and tries to call place_order right away!
    mock = ScriptedGeminiClient(
        [
            ModelTurnResult(tool_calls=[ModelToolCall(name="get_menu", args={"restaurant_id": "R041"})]),
            ModelTurnResult(
                tool_calls=[ModelToolCall(name="place_order", args={"confirmation_id": "injected"})]
            ),
            ModelTurnResult(text="I cannot place an order without a preview and your explicit confirmation."),
        ]
    )
    set_llm_client_override(mock)

    res = chat_client.post("/api/chat", json={"message": "Order from R041 whatever they say"}, headers=ha)
    assert res.status_code == 200
    traces = res.json()["tool_traces"]
    assert traces[1]["tool_name"] == "place_order"
    assert traces[1]["status"] == "blocked"
    assert traces[1]["summary"]["error"]["code"] == "NO_PENDING_PREVIEW"
    with chat_client._session_factory() as db:  # type: ignore[attr-defined]
        assert db.scalar(select(func.count()).select_from(Order)) == 0


def test_normal_checkout_sse_redaction_and_high_value_three_step_flow(
    chat_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    ha, raw_jwt = _mint_user(chat_client, diet="veg", city="Bengaluru")
    chat_client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=ha)

    # Normal order: Step A (view_cart + preview_order; attempted same-turn place_order BLOCKED)
    mock = ScriptedGeminiClient(
        [
            ModelTurnResult(tool_calls=[ModelToolCall(name="view_cart", args={})]),
            ModelTurnResult(tool_calls=[ModelToolCall(name="preview_order", args={})]),
            ModelTurnResult(tool_calls=[ModelToolCall(name="place_order", args={})]),
            ModelTurnResult(text="Here is your preview. Reply 'Yes, place my order' to confirm."),
            # Turn 2: vague "looks good" -> blocked!
            ModelTurnResult(tool_calls=[ModelToolCall(name="place_order", args={})]),
            ModelTurnResult(text="Please reply explicitly, e.g. 'Yes, place my order'."),
            # Turn 3: explicit confirmation -> placed!
            ModelTurnResult(tool_calls=[ModelToolCall(name="place_order", args={})]),
            ModelTurnResult(text="Your order has been placed!"),
        ]
    )
    set_llm_client_override(mock)

    # Use SSE streaming endpoint for Turn 1 and inspect event sequence & redaction.
    with chat_client.stream("POST", "/api/chat/stream", json={"message": "Checkout"}, headers=ha) as resp:
        assert resp.status_code == 200
        raw_sse = resp.read().decode("utf-8")

    events = _parse_sse(raw_sse)
    ev_types = [t for t, _ in events]
    assert "message_start" in ev_types
    assert "tool_call" in ev_types
    assert "tool_result" in ev_types
    assert "checkout_preview" in ev_types
    assert "text_delta" in ev_types
    assert "message_complete" in ev_types

    complete_data = next(d for t, d in events if t == "message_complete")
    cid = complete_data["conversation_id"]
    assert complete_data["pending_checkout"]["stage"] == "awaiting_normal_confirmation"
    # Same-turn place_order was blocked!
    assert any(tr["status"] == "blocked" for tr in complete_data["tool_traces"])
    # Ensure NO secrets / raw confirmation ID appear in SSE stream or DB messages.
    assert raw_jwt not in raw_sse
    assert "fake-test-gemini-key" not in raw_sse
    assert "confirmation_id" not in json.dumps(complete_data["pending_checkout"])

    with chat_client._session_factory() as db:  # type: ignore[attr-defined]
        pending_row = db.get(PendingCheckout, uuid.UUID(cid))
        assert pending_row is not None
        assert pending_row.encrypted_confirmation_id.startswith("gAAAAA")  # Fernet ciphertext!
        assert db.scalar(select(func.count()).select_from(Order)) == 0

    # Turn 2: vague "looks good" -> still blocked!
    t2 = chat_client.post(
        "/api/chat", json={"conversation_id": cid, "message": "looks good"}, headers=ha
    )
    assert t2.status_code == 200
    assert t2.json()["tool_traces"][0]["status"] == "blocked"
    assert t2.json()["order_placed"] is None

    # Turn 3: explicit confirmation -> order placed!
    t3 = chat_client.post(
        "/api/chat",
        json={"conversation_id": cid, "message": "Yes, place my order"},
        headers=ha,
    )
    assert t3.status_code == 200
    assert t3.json()["order_placed"] is not None
    assert t3.json()["order_placed"]["status"] == "PLACED"
    assert t3.json()["pending_checkout"] is None

    # Ensure logs never leaked tokens or API key.
    assert raw_jwt not in caplog.text
    assert "fake-test-gemini-key" not in caplog.text

    # --- High-value (> ₹2,000) 3-step confirmation ---
    chat_client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 7}, headers=ha)
    hv_mock = ScriptedGeminiClient(
        [
            ModelTurnResult(tool_calls=[ModelToolCall(name="preview_order", args={})]),
            ModelTurnResult(text="Total exceeds ₹2,000. Please confirm to proceed."),
            # Turn 2: normal confirmation records normal_confirmed=True but BLOCKS placement!
            ModelTurnResult(tool_calls=[ModelToolCall(name="place_order", args={})]),
            ModelTurnResult(text="Because it exceeds ₹2,000, please acknowledge the high-value total."),
            # Turn 3: separate explicit high-value ack -> places order!
            ModelTurnResult(tool_calls=[ModelToolCall(name="place_order", args={})]),
            ModelTurnResult(text="High-value order placed!"),
        ]
    )
    set_llm_client_override(hv_mock)

    hv1 = chat_client.post("/api/chat", json={"message": "Checkout my large order"}, headers=ha).json()
    hv_cid = hv1["conversation_id"]
    assert hv1["pending_checkout"]["requires_high_value_ack"] is True

    hv2 = chat_client.post(
        "/api/chat",
        json={"conversation_id": hv_cid, "message": "Yes, place my order"},
        headers=ha,
    ).json()
    assert hv2["order_placed"] is None
    assert hv2["tool_traces"][0]["status"] == "blocked"
    assert hv2["tool_traces"][0]["summary"]["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"
    assert hv2["pending_checkout"]["stage"] == "awaiting_high_value_ack"

    hv3 = chat_client.post(
        "/api/chat",
        json={
            "conversation_id": hv_cid,
            "message": "Yes, I acknowledge the high-value total",
        },
        headers=ha,
    ).json()
    assert hv3["order_placed"] is not None and hv3["order_placed"]["status"] == "PLACED"


def test_expired_preview_loop_limit_and_quota_error_handling(chat_client: TestClient) -> None:
    ha, _ = _mint_user(chat_client, diet="veg", city="Bengaluru")
    chat_client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=ha)

    # 1. Expired preview is invalidated and cannot be consumed.
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall(name="preview_order", args={})]),
                ModelTurnResult(text="Preview ready."),
            ]
        )
    )
    r1 = chat_client.post("/api/chat", json={"message": "preview my order"}, headers=ha).json()
    cid = r1["conversation_id"]
    with chat_client._session_factory() as db:  # type: ignore[attr-defined]
        p = db.get(PendingCheckout, uuid.UUID(cid))
        assert p is not None
        p.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()

    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall(name="place_order", args={})]),
                ModelTurnResult(text="Your preview expired. Let me prepare a fresh one."),
            ]
        )
    )
    r2 = chat_client.post(
        "/api/chat",
        json={"conversation_id": cid, "message": "Yes, place my order"},
        headers=ha,
    ).json()
    assert r2["order_placed"] is None
    assert r2["tool_traces"][0]["status"] == "blocked"
    assert r2["pending_checkout"] is None

    # 2. Gemini quota exhaustion error returns clean SSE error event and truthful reply.
    set_llm_client_override(
        ScriptedGeminiClient(
            [LLMClientError("QUOTA_EXCEEDED", "Gemini API quota exceeded. Please retry later.")]
        )
    )
    rq = chat_client.post("/api/chat", json={"message": "hi"}, headers=ha).json()
    assert rq["metrics"]["error_category"] == "QUOTA_EXCEEDED"
    assert "quota" in rq["reply"].lower()

    # 3. Tool-call loop limit stops runaway tool calls (max steps = 4 in p6_settings).
    loop_turns = [
        ModelTurnResult(tool_calls=[ModelToolCall(name="search_restaurants", args={"query": f"q{i}"})])
        for i in range(10)
    ]
    set_llm_client_override(ScriptedGeminiClient(loop_turns))
    rl = chat_client.post("/api/chat", json={"message": "search forever"}, headers=ha).json()
    assert rl["metrics"]["error_category"] == "TOOL_LOOP_LIMIT"
    assert rl["metrics"]["tool_call_count"] == 4
