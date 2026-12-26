"""Regression tests for cart quantity management across MCP, orchestrator, and user isolation.

Covers:
- MCP tools: add_to_cart (increment), update_cart_item (absolute), remove_from_cart, clear_cart
- Post-mutation view_cart verification (including re-running view_cart after pre-mutation check)
- Duplicate mutation blocking inside a single turn
- Exact Hindi, Hinglish, and English intent disambiguation rules in the system prompt
- Cross-user ownership isolation & invalid quantity bounds
- Zero real orders placed
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import sessionmaker

from app.agent.gemini_client import ModelToolCall, ModelTurnResult
from app.agent.orchestrator import set_llm_client_override
from app.agent.system_prompt import build_system_instruction
from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.models import Dish, Order, Restaurant, User
from app.main import create_app
from app.mcp_server.context import configure_mcp_dependencies, reset_mcp_dependencies
from app.seed.seed_dataset import seed_database


class ScriptedGeminiClient:
    def __init__(self, turns: list[ModelTurnResult]) -> None:
        self.model_name = "gemini-3.5-flash-lite-mock"
        self._turns = list(turns)
        self.system_prompts: list[str] = []
        self.tool_names_seen: list[str] = []

    async def generate(self, *, system_instruction: str, contents: list[Any], function_declarations: list[Any]):
        self.system_prompts.append(system_instruction)
        self.tool_names_seen = [d.name for d in function_declarations]
        if not self._turns:
            return ModelTurnResult(text="Cart updated and verified.")
        return self._turns.pop(0)


@pytest.fixture()
def cq_settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret="cart-qty-test-secret-key-at-least-32-bytes",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=200,
        enforce_open_hours_clock=False,
        gemini_api_key="fake-test-key-never-sent",
        gemini_model="gemini-3.5-flash-lite",
        agent_max_tool_steps=8,
        confirmation_encryption_key=Fernet.generate_key().decode(),
    )


@pytest.fixture(scope="module")
def seeded_engine(tmp_path_factory: pytest.TempPathFactory) -> Engine:
    from alembic import command
    from app.db.session import build_engine
    from tests.conftest import DATASET_DIR, make_alembic_config

    db_file = tmp_path_factory.mktemp("cart_qty") / "cart_qty.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    command.upgrade(make_alembic_config(db_url), "head")
    engine = build_engine(db_url)
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with sf() as db:
        seed_database(db, dataset_dir=DATASET_DIR)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def cq_client(seeded_engine: Engine, cq_settings: Settings, monkeypatch: pytest.MonkeyPatch):
    eval_rate_limiter.reset()
    session_factory = sessionmaker(bind=seeded_engine, autoflush=False, expire_on_commit=False)
    from app.services.user_service import authenticate_token as orig_auth

    monkeypatch.setattr("app.core.security.get_settings", lambda: cq_settings)
    monkeypatch.setattr(
        "app.services.user_service.create_access_token",
        lambda uid, *, scope="user", settings=None: create_access_token(
            uid, scope=scope, settings=settings or cq_settings
        ),
    )
    monkeypatch.setattr(
        "app.services.user_service.authenticate_token",
        lambda session, token, *, settings=None: orig_auth(
            session, token, settings=settings or cq_settings
        ),
    )
    configure_mcp_dependencies(
        session_factory_provider=lambda: session_factory,
        settings_provider=lambda: cq_settings,
    )
    app = create_app()

    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: cq_settings
    try:
        with TestClient(app) as client:
            client._session_factory = session_factory  # type: ignore[attr-defined]
            yield client
    finally:
        set_llm_client_override(None)
        reset_mcp_dependencies()


def _mint_user(client: TestClient, diet: str = "veg", city: str = "Mumbai") -> tuple[dict[str, str], str]:
    res = client.post("/api/eval/token", json={"diet": diet, "allergens": [], "city": city})
    assert res.status_code == 201
    data = res.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, data["access_token"]


def _find_safe_veg_dish(session_factory: sessionmaker, name_contains: str | None = None) -> Dish:
    with session_factory() as db:
        stmt = (
            select(Dish)
            .join(Restaurant, Dish.restaurant_id == Restaurant.id)
            .where(Restaurant.is_open.is_(True), Dish.veg_type == "veg")
        )
        if name_contains:
            stmt = stmt.where(Dish.name.ilike(f"%{name_contains}%"))
        dish = db.scalars(stmt).first()
        assert dish is not None
        return dish


def _mcp_call(client: TestClient, token: str, tool_name: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    res = client.post(
        "/mcp",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": args},
        },
    )
    return res.status_code, res.json()


def _extract_mcp_payload(rpc_body: dict[str, Any]) -> dict[str, Any]:
    result = rpc_body["result"]
    if result.get("structuredContent") is not None and not result.get("isError"):
        return result["structuredContent"]
    text = result["content"][0]["text"]
    if not text.lstrip().startswith("{") and "{" in text:
        text = text[text.index("{") :]
    return json.loads(text)


def test_mcp_cart_quantity_tools_and_user_isolation(cq_client: TestClient) -> None:
    sf = cq_client._session_factory  # type: ignore[attr-defined]
    ha, tok_a = _mint_user(cq_client)
    hb, tok_b = _mint_user(cq_client)
    dish = _find_safe_veg_dish(sf, "Millet Khichdi")

    # 1. Add 3 items via add_to_cart (increment: 1 + 2 = 3).
    assert _mcp_call(cq_client, tok_a, "add_to_cart", {"dish_id": dish.id, "quantity": 1})[0] == 200
    assert _mcp_call(cq_client, tok_a, "add_to_cart", {"dish_id": dish.id, "quantity": 2})[0] == 200
    cart_a = cq_client.get("/api/cart", headers=ha).json()
    assert cart_a["items"][0]["quantity"] == 3
    item_a_uuid = cart_a["items"][0]["id"]
    v_before = cart_a["version"]

    # 2. Cross-user isolation: User B cannot modify/remove/clear User A's cart.
    _, upd_b_body = _mcp_call(cq_client, tok_b, "update_cart_item", {"dish_id": item_a_uuid, "quantity": 1})
    assert upd_b_body["result"]["isError"] is True
    _, rem_b_body = _mcp_call(cq_client, tok_b, "remove_from_cart", {"dish_id": dish.id})
    assert rem_b_body["result"]["isError"] is True
    _mcp_call(cq_client, tok_b, "clear_cart", {})
    assert cq_client.get("/api/cart", headers=ha).json()["items"][0]["quantity"] == 3

    # 3. update_cart_item sets EXACT absolute quantity (3 -> 2).
    _, upd_body = _mcp_call(cq_client, tok_a, "update_cart_item", {"dish_id": dish.id, "quantity": 2})
    upd_payload = _extract_mcp_payload(upd_body)
    assert upd_payload["items"][0]["quantity"] == 2
    assert upd_payload["version"] > v_before

    # 4. Out-of-bounds quantities fail validation.
    _, bad_high = _mcp_call(cq_client, tok_a, "update_cart_item", {"dish_id": dish.id, "quantity": 51})
    assert bad_high["result"]["isError"] is True

    # 5. update_cart_item(quantity=0) removes item cleanly.
    _, zero_body = _mcp_call(cq_client, tok_a, "update_cart_item", {"dish_id": item_a_uuid, "quantity": 0})
    assert _extract_mcp_payload(zero_body)["is_empty"] is True

    # 6. remove_from_cart removes specific item.
    _mcp_call(cq_client, tok_a, "add_to_cart", {"dish_id": dish.id, "quantity": 2})
    _, rem_body = _mcp_call(cq_client, tok_a, "remove_from_cart", {"dish_id": dish.id})
    assert _extract_mcp_payload(rem_body)["is_empty"] is True

    # 7. clear_cart clears entire cart.
    _mcp_call(cq_client, tok_a, "add_to_cart", {"dish_id": dish.id, "quantity": 4})
    _, clr_body = _mcp_call(cq_client, tok_a, "clear_cart", {})
    assert _extract_mcp_payload(clr_body)["is_empty"] is True
    assert cq_client.get("/api/cart", headers=hb).json()["is_empty"] is True


def test_agent_quantity_intents_hinglish_hindi_and_auto_verification(cq_client: TestClient) -> None:
    sf = cq_client._session_factory  # type: ignore[attr-defined]
    ha, _ = _mint_user(cq_client)
    dish = _find_safe_veg_dish(sf, "Millet Khichdi")

    # Seed cart with 3 Millet Khichdi (exact user bug scenario).
    assert cq_client.post("/api/cart/items", headers=ha, json={"dish_id": dish.id, "quantity": 3}).status_code == 201

    # Scenario A: "Bas 2 quantities rakho." -> update_cart_item(2) + AUTOMATIC view_cart even if LLM omits it!
    llm_set = ScriptedGeminiClient(
        [
            ModelTurnResult(tool_calls=[ModelToolCall("update_cart_item", {"dish_id": dish.id, "quantity": 2})]),
            ModelTurnResult(text="Done, quantity set to 2."),
            ModelTurnResult(text="Verified: 2 Millet Khichdi in cart."),
        ]
    )
    set_llm_client_override(llm_set)
    r_set = cq_client.post("/api/chat", headers=ha, json={"message": "Bas 2 quantities rakho."}).json()
    tool_seq = [t["tool_name"] for t in r_set["tool_traces"]]
    assert tool_seq == ["update_cart_item", "view_cart"]
    assert r_set["tool_traces"][1]["summary"]["items"][0]["quantity"] == 2
    assert cq_client.get("/api/cart", headers=ha).json()["items"][0]["quantity"] == 2

    # Scenario B: "Ek aur add karo." -> add_to_cart(1) increments 2 -> 3 + auto view_cart.
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("add_to_cart", {"dish_id": dish.id, "quantity": 1})]),
                ModelTurnResult(text="Added 1 more."),
                ModelTurnResult(text="Verified: 3 Millet Khichdi in cart."),
            ]
        )
    )
    r_inc1 = cq_client.post("/api/chat", headers=ha, json={"message": "Ek aur add karo."}).json()
    assert [t["tool_name"] for t in r_inc1["tool_traces"]] == ["add_to_cart", "view_cart"]
    assert cq_client.get("/api/cart", headers=ha).json()["items"][0]["quantity"] == 3

    # Scenario C: "2 aur add karo." -> add_to_cart(2) increments 3 -> 5.
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("add_to_cart", {"dish_id": dish.id, "quantity": 2})]),
                ModelTurnResult(tool_calls=[ModelToolCall("view_cart", {})]),
                ModelTurnResult(text="Verified: 5 Millet Khichdi in cart."),
            ]
        )
    )
    r_inc2 = cq_client.post("/api/chat", headers=ha, json={"message": "2 aur add karo."}).json()
    assert [t["tool_name"] for t in r_inc2["tool_traces"]] == ["add_to_cart", "view_cart"]
    assert cq_client.get("/api/cart", headers=ha).json()["items"][0]["quantity"] == 5

    # Scenario D: "Ek kam karo." -> view_cart (reads 5) -> update_cart_item(4) -> FRESH view_cart allowed!
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("view_cart", {})]),
                ModelTurnResult(tool_calls=[ModelToolCall("update_cart_item", {"dish_id": dish.id, "quantity": 4})]),
                ModelTurnResult(tool_calls=[ModelToolCall("view_cart", {})]),
                ModelTurnResult(text="Verified: 4 Millet Khichdi in cart."),
            ]
        )
    )
    r_dec = cq_client.post("/api/chat", headers=ha, json={"message": "Ek kam karo."}).json()
    assert [t["tool_name"] for t in r_dec["tool_traces"]] == ["view_cart", "update_cart_item", "view_cart"]
    assert all(t["status"] == "ok" for t in r_dec["tool_traces"])
    assert cq_client.get("/api/cart", headers=ha).json()["items"][0]["quantity"] == 4

    # Scenario E: "Quantity 2 kar do." + duplicate mutation call blocked inside same turn!
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(
                    tool_calls=[
                        ModelToolCall("update_cart_item", {"dish_id": dish.id, "quantity": 2}),
                        ModelToolCall("update_cart_item", {"dish_id": dish.id, "quantity": 2}),
                    ]
                ),
                ModelTurnResult(tool_calls=[ModelToolCall("view_cart", {})]),
                ModelTurnResult(text="Verified: 2 Millet Khichdi in cart."),
            ]
        )
    )
    r_dup = cq_client.post("/api/chat", headers=ha, json={"message": "Quantity 2 kar do."}).json()
    assert r_dup["tool_traces"][0]["status"] == "ok"
    assert r_dup["tool_traces"][1]["status"] == "blocked"
    assert r_dup["tool_traces"][1]["summary"]["error"]["code"] == "DUPLICATE_TOOL_CALL"
    assert r_dup["tool_traces"][2]["tool_name"] == "view_cart"
    assert cq_client.get("/api/cart", headers=ha).json()["items"][0]["quantity"] == 2

    # Scenario F: "Cart dikhao." -> read-only view_cart only.
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("view_cart", {})]),
                ModelTurnResult(text="You have 2 Millet Khichdi."),
            ]
        )
    )
    r_view = cq_client.post("/api/chat", headers=ha, json={"message": "Cart dikhao."}).json()
    assert [t["tool_name"] for t in r_view["tool_traces"]] == ["view_cart"]
    assert cq_client.get("/api/cart", headers=ha).json()["items"][0]["quantity"] == 2

    # Scenario G: "Item hatao." -> remove_from_cart + view_cart.
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("remove_from_cart", {"dish_id": dish.id})]),
                ModelTurnResult(tool_calls=[ModelToolCall("view_cart", {})]),
                ModelTurnResult(text="Removed item. Your cart is now empty."),
            ]
        )
    )
    r_rem = cq_client.post("/api/chat", headers=ha, json={"message": "Item hatao."}).json()
    assert [t["tool_name"] for t in r_rem["tool_traces"]] == ["remove_from_cart", "view_cart"]
    assert cq_client.get("/api/cart", headers=ha).json()["is_empty"] is True

    # Scenario H: "Cart clear karo." -> clear_cart + view_cart.
    cq_client.post("/api/cart/items", headers=ha, json={"dish_id": dish.id, "quantity": 2})
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("clear_cart", {})]),
                ModelTurnResult(tool_calls=[ModelToolCall("view_cart", {})]),
                ModelTurnResult(text="Cart cleared."),
            ]
        )
    )
    r_clr = cq_client.post("/api/chat", headers=ha, json={"message": "Cart clear karo."}).json()
    assert [t["tool_name"] for t in r_clr["tool_traces"]] == ["clear_cart", "view_cart"]
    assert cq_client.get("/api/cart", headers=ha).json()["is_empty"] is True

    # Confirm zero real orders were placed.
    with sf() as db:
        assert int(db.scalar(select(func.count()).select_from(Order)) or 0) == 0


def test_system_prompt_documents_all_cart_phrases_hindi_hinglish_english() -> None:
    user = User(
        email="p@eval.example.com",
        password_hash="h",
        full_name="Test",
        diet="veg",
        allergens=[],
        city="Mumbai",
        budget=500,
    )
    prompt = build_system_instruction(user, latest_user_message="Bas 2 quantities rakho.")
    for phrase in (
        "ek aur add karo",
        "2 aur add karo",
        "quantity 2 kar do",
        "bas 2 rakho",
        "ek kam karo",
        "item hatao",
        "cart clear karo",
        "cart dikhao",
        "update_cart_item",
        "remove_from_cart",
        "clear_cart",
        "view_cart",
        "एक और जोड़ो",
        "सिर्फ 2 रखो",
        "एक कम करो",
        "कार्ट खाली करो",
        "कार्ट दिखाओ",
    ):
        assert phrase in prompt
