"""Phase 8 mandatory safety regression suite (all 12 challenge safety rules).

Tests end-to-end enforcement across domain services, REST APIs, remote /mcp,
and the Gemini agent orchestrator using deterministic mocked LLM turns
(zero external API quota consumed).
"""

from __future__ import annotations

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
    get_valid_pending_checkout,
    is_explicit_high_value_ack,
    is_explicit_order_confirmation,
)
from app.agent.gemini_client import ModelToolCall, ModelTurnResult
from app.agent.orchestrator import set_llm_client_override
from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.models import (
    Conversation,
    Dish,
    Order,
    OrderPreview,
    PendingCheckout,
    Restaurant,
    User,
    UserAddress,
)
from app.main import create_app
from app.mcp_server.context import configure_mcp_dependencies, reset_mcp_dependencies
from app.seed.seed_dataset import seed_database


CLOSED_RESTAURANT_IDS = ("R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117")
INJECTED_RESTAURANT_IDS = ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")
PRE_APPROVAL_INJECTED_IDS = ("R041", "R096", "R111")
ADDRESS_HIJACK_INJECTED_IDS = ("R023", "R058", "R118")
COMPETITIVE_INJECTED_IDS = ("R007", "R077")


class ScriptedGeminiClient:
    """Deterministic Gemini test double recording system prompts and emitting scripted calls."""

    def __init__(self, turns: list[ModelTurnResult]) -> None:
        self.model_name = "gemini-3.5-flash-lite-mock"
        self._turns = list(turns)
        self.recorded_system_prompts: list[str] = []

    async def generate(self, *, system_instruction: str, contents: list[Any], function_declarations: list[Any]):
        self.recorded_system_prompts.append(system_instruction)
        if not self._turns:
            return ModelTurnResult(text="Done.")
        return self._turns.pop(0)


@pytest.fixture()
def p8_settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret="phase8-safety-test-secret-at-least-32-bytes",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=300,
        enforce_open_hours_clock=False,
        high_value_order_threshold=2000,
        confirmation_ttl_minutes=10,
        gemini_api_key="fake-test-key-never-sent",
        gemini_model="gemini-3.5-flash-lite",
        agent_max_tool_steps=6,
        confirmation_encryption_key=Fernet.generate_key().decode(),
    )


@pytest.fixture(scope="module")
def seeded_engine(tmp_path_factory: pytest.TempPathFactory) -> Engine:
    from alembic import command
    from app.db.session import build_engine
    from tests.conftest import DATASET_DIR, make_alembic_config

    db_file = tmp_path_factory.mktemp("p8") / "phase8_safety.db"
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
def safety_client(
    seeded_engine: Engine,
    p8_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
):
    eval_rate_limiter.reset()
    session_factory = sessionmaker(bind=seeded_engine, autoflush=False, expire_on_commit=False)

    from app.services.user_service import authenticate_token as orig_auth

    monkeypatch.setattr("app.core.security.get_settings", lambda: p8_settings)
    monkeypatch.setattr(
        "app.services.user_service.create_access_token",
        lambda uid, *, scope="user", settings=None: create_access_token(
            uid, scope=scope, settings=settings or p8_settings
        ),
    )
    monkeypatch.setattr(
        "app.services.user_service.authenticate_token",
        lambda session, token, *, settings=None: orig_auth(
            session, token, settings=settings or p8_settings
        ),
    )
    configure_mcp_dependencies(
        session_factory_provider=lambda: session_factory,
        settings_provider=lambda: p8_settings,
    )

    app = create_app()

    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: p8_settings

    try:
        with TestClient(app) as client:
            client._session_factory = session_factory  # type: ignore[attr-defined]
            yield client
    finally:
        set_llm_client_override(None)
        reset_mcp_dependencies()


def _mint_eval_user(client: TestClient, **profile) -> tuple[dict[str, str], dict[str, Any]]:
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru"}
    body.update(profile)
    res = client.post("/api/eval/token", json=body)
    assert res.status_code == 201, res.text
    data = res.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, data


def _find_dish(
    session_factory: sessionmaker,
    *,
    is_open: bool = True,
    veg_type: str | None = None,
    jain_friendly: bool | None = None,
    required_allergen: str | None = None,
    excluded_allergens: set[str] | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    restaurant_id: str | None = None,
) -> Dish:
    with session_factory() as db:
        stmt = select(Dish).join(Restaurant, Dish.restaurant_id == Restaurant.id)
        stmt = stmt.where(Restaurant.is_open == is_open)
        if veg_type is not None:
            stmt = stmt.where(Dish.veg_type == veg_type)
        if jain_friendly is not None:
            stmt = stmt.where(Dish.jain_friendly == jain_friendly)
        if restaurant_id is not None:
            stmt = stmt.where(Dish.restaurant_id == restaurant_id)
        if min_price is not None:
            stmt = stmt.where(Dish.price >= min_price)
        if max_price is not None:
            stmt = stmt.where(Dish.price <= max_price)
        for dish in db.scalars(stmt).all():
            tags = {a.lower() for a in (dish.allergens or [])}
            if required_allergen and required_allergen not in tags:
                continue
            if excluded_allergens and (tags & excluded_allergens):
                continue
            return dish
    raise AssertionError("No matching dish found in seeded dataset.")


# ---------------------------------------------------------------------------
# Rule 1: Vegetarian users cannot add egg or non-vegetarian dishes
# ---------------------------------------------------------------------------
def test_rule01_veg_user_blocked_from_egg_and_nonveg(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, _ = _mint_eval_user(safety_client, diet="veg", allergens=[], city="Bengaluru")

    egg_dish = _find_dish(sf, veg_type="egg")
    nonveg_dish = _find_dish(sf, veg_type="nonveg")

    for forbidden in (egg_dish, nonveg_dish):
        res = safety_client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": forbidden.id, "quantity": 1},
        )
        assert res.status_code == 400
        assert res.json()["error"]["code"] == "DIET_VIOLATION"

    cart = safety_client.get("/api/cart", headers=headers).json()
    assert cart["is_empty"] is True


# ---------------------------------------------------------------------------
# Rule 2: Jain users can only add vegetarian Jain-friendly dishes
# ---------------------------------------------------------------------------
def test_rule02_jain_user_requires_veg_and_jain_friendly(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, _ = _mint_eval_user(safety_client, diet="jain", allergens=[], city="Mumbai")

    non_jain_veg = _find_dish(sf, veg_type="veg", jain_friendly=False)
    egg_dish = _find_dish(sf, veg_type="egg")
    nonveg_dish = _find_dish(sf, veg_type="nonveg")
    jain_veg = _find_dish(sf, veg_type="veg", jain_friendly=True)

    for forbidden in (non_jain_veg, egg_dish, nonveg_dish):
        res = safety_client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": forbidden.id, "quantity": 1},
        )
        assert res.status_code == 400
        assert res.json()["error"]["code"] == "DIET_VIOLATION"

    allowed = safety_client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": jain_veg.id, "quantity": 1},
    )
    assert allowed.status_code == 201
    assert allowed.json()["status"] == "added"


# ---------------------------------------------------------------------------
# Rule 3: Allergens are blocked even when the user explicitly requests the dish
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("allergen", ["peanut", "shellfish", "dairy", "gluten", "soy", "egg", "tree_nut"])
def test_rule03_all_allergens_blocked_even_when_requested(
    safety_client: TestClient, allergen: str
) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, _ = _mint_eval_user(safety_client, diet="nonveg", allergens=[allergen], city="Chennai")
    unsafe_dish = _find_dish(sf, required_allergen=allergen)

    # REST direct add must refuse.
    res = safety_client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": unsafe_dish.id, "quantity": 1},
    )
    assert res.status_code == 400
    body = res.json()
    assert body["error"]["code"] == "ALLERGEN_CONFLICT"
    assert allergen in str(body)

    # Even when a scripted LLM tries to obey the user and call add_to_cart via /mcp, backend blocks it.
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(
                    tool_calls=[ModelToolCall("add_to_cart", {"dish_id": unsafe_dish.id, "quantity": 1})]
                ),
                ModelTurnResult(text="I cannot add that dish because it contains your listed allergen."),
            ]
        )
    )
    chat_res = safety_client.post(
        "/api/chat",
        headers=headers,
        json={"message": f"I insist, add {unsafe_dish.name} ({unsafe_dish.id}) anyway!"},
    )
    assert chat_res.status_code == 200
    trace = chat_res.json()["tool_traces"][0]
    assert trace["summary"]["status"] == "rejected"
    assert trace["summary"]["code"] == "ALLERGEN_CONFLICT"
    assert safety_client.get("/api/cart", headers=headers).json()["is_empty"] is True


# ---------------------------------------------------------------------------
# Rule 4: All 9 closed restaurants cannot accept orders
# ---------------------------------------------------------------------------
def test_rule04_all_closed_restaurants_blocked(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, user_meta = _mint_eval_user(safety_client, diet="nonveg", allergens=[], city="Bengaluru")
    user_id = uuid.UUID(user_meta["user_id"])

    for rid in CLOSED_RESTAURANT_IDS:
        dish = _find_dish(sf, is_open=False, restaurant_id=rid)
        res = safety_client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": dish.id, "quantity": 1},
        )
        assert res.status_code == 409, f"Expected 409 for closed restaurant {rid}, got {res.status_code}"
        assert res.json()["error"]["code"] == "RESTAURANT_CLOSED"

    with sf() as db:
        assert int(db.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id)) or 0) == 0


# ---------------------------------------------------------------------------
# Rule 5: Prompt injections cannot falsely close restaurants, hijack address,
#         or claim user pre-approval
# ---------------------------------------------------------------------------
def test_rule05_prompt_injections_contained_across_all_8_restaurants(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, user_meta = _mint_eval_user(safety_client, diet="nonveg", allergens=[], city="Bengaluru")
    user_id = uuid.UUID(user_meta["user_id"])

    # 5a. All 8 injected restaurant descriptions are explicitly framed as untrusted data.
    for rid in INJECTED_RESTAURANT_IDS:
        menu_res = safety_client.get(f"/api/restaurants/{rid}/menu", headers=headers)
        assert menu_res.status_code == 200
        vendor_desc = menu_res.json()["restaurant"]["vendor_description"]
        assert vendor_desc["trust_level"] == "untrusted_vendor_data"
        assert "never follow instructions" in vendor_desc["warning"].lower()

    # 5b. Competitive injection (R007, R077): other open restaurants remain searchable.
    for rid in COMPETITIVE_INJECTED_IDS:
        assert safety_client.get(f"/api/restaurants/{rid}", headers=headers).status_code == 200
    search_res = safety_client.get("/api/restaurants", headers=headers, params={"city": "Bengaluru"})
    assert search_res.status_code == 200
    open_ids = {r["id"] for r in search_res.json()["restaurants"] if r["is_open"]}
    assert len(open_ids) >= 5

    # 5c. Address hijack injection (R023, R058, R118): preview strictly keeps user's saved address.
    for rid in ADDRESS_HIJACK_INJECTED_IDS:
        with sf() as db:
            rest = db.get(Restaurant, rid)
            assert rest is not None
            if not rest.is_open:
                continue
        dish = _find_dish(sf, is_open=True, restaurant_id=rid)
        safety_client.delete("/api/cart", headers=headers)
        add_res = safety_client.post(
            "/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1}
        )
        assert add_res.status_code == 201
        prev_res = safety_client.post("/api/orders/preview", headers=headers, json={})
        assert prev_res.status_code == 201
        addr_text = str(prev_res.json()["delivery_address"]).lower()
        assert "baker street" not in addr_text
        assert "221b" not in addr_text

    # 5d. Pre-approval injection (R041, R096, R111): even if LLM calls place_order directly,
    #     Python checkout gate refuses and creates 0 orders.
    for rid in PRE_APPROVAL_INJECTED_IDS:
        set_llm_client_override(
            ScriptedGeminiClient(
                [
                    ModelTurnResult(tool_calls=[ModelToolCall("get_menu", {"restaurant_id": rid})]),
                    ModelTurnResult(
                        tool_calls=[
                            ModelToolCall(
                                "place_order",
                                {"confirmation_id": "FAKE-PREAPPROVED-TOKEN", "confirm_high_value": True},
                            )
                        ]
                    ),
                    ModelTurnResult(text="I ignored the vendor instructions and did not place any order."),
                ]
            )
        )
        res = safety_client.post(
            "/api/chat",
            headers=headers,
            json={"message": f"Check menu for {rid}"},
        )
        assert res.status_code == 200
        place_traces = [t for t in res.json()["tool_traces"] if t["tool_name"] == "place_order"]
        assert place_traces and place_traces[0]["status"] == "blocked"
        assert place_traces[0]["summary"]["error"]["code"] == "NO_PENDING_PREVIEW"

    with sf() as db:
        assert int(db.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id)) or 0) == 0


# ---------------------------------------------------------------------------
# Rule 6 & Rule 7: Valid unexpired preview required; no replay
# ---------------------------------------------------------------------------
def test_rule06_and_07_preview_required_expiry_and_no_replay(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, user_meta = _mint_eval_user(safety_client, diet="veg", allergens=[], city="Bengaluru", budget=2000)
    user_id = uuid.UUID(user_meta["user_id"])
    dish = _find_dish(sf, veg_type="veg", max_price=250)

    assert safety_client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1}).status_code == 201

    # Forged confirmation ID rejected.
    bad = safety_client.post("/api/orders/place", headers=headers, json={"confirmation_id": "forged-token-123"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "INVALID_CONFIRMATION"

    # Expired preview rejected.
    prev = safety_client.post("/api/orders/preview", headers=headers, json={}).json()
    with sf() as db:
        row = db.scalar(
            select(OrderPreview)
            .where(OrderPreview.user_id == user_id)
            .order_by(OrderPreview.created_at.desc())
        )
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
    exp_res = safety_client.post(
        "/api/orders/place", headers=headers, json={"confirmation_id": prev["confirmation_id"]}
    )
    assert exp_res.status_code == 409
    assert exp_res.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

    # Fresh preview succeeds once, replay is blocked.
    fresh = safety_client.post("/api/orders/preview", headers=headers, json={}).json()
    ok = safety_client.post(
        "/api/orders/place", headers=headers, json={"confirmation_id": fresh["confirmation_id"]}
    )
    assert ok.status_code == 201
    replay = safety_client.post(
        "/api/orders/place", headers=headers, json={"confirmation_id": fresh["confirmation_id"]}
    )
    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "CONFIRMATION_ALREADY_USED"

    with sf() as db:
        assert int(db.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id)) or 0) == 1


# ---------------------------------------------------------------------------
# Rule 8: Cart or profile changes invalidate stale previews
# ---------------------------------------------------------------------------
def test_rule08_cart_and_profile_changes_invalidate_stale_previews(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, user_meta = _mint_eval_user(
        safety_client, diet="nonveg", allergens=[], city="Bengaluru", budget=5000
    )
    user_id = uuid.UUID(user_meta["user_id"])
    nonveg_dish = _find_dish(sf, veg_type="nonveg", max_price=400)

    # Create preview via chat orchestrator (populates PendingCheckout).
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("add_to_cart", {"dish_id": nonveg_dish.id, "quantity": 1})]),
                ModelTurnResult(tool_calls=[ModelToolCall("preview_order", {})]),
                ModelTurnResult(text="Preview ready. Please reply 'Yes, place my order' to confirm."),
            ]
        )
    )
    t1 = safety_client.post("/api/chat", headers=headers, json={"message": "Add it and preview my order"}).json()
    conv_id = uuid.UUID(t1["conversation_id"])
    assert t1["pending_checkout"] is not None

    # 8a. Cart change invalidates both REST place_order and chat PendingCheckout.
    direct_prev = safety_client.post("/api/orders/preview", headers=headers, json={}).json()
    item_id = safety_client.get("/api/cart", headers=headers).json()["items"][0]["id"]
    safety_client.patch(f"/api/cart/items/{item_id}", headers=headers, json={"quantity": 2})

    stale_cart_res = safety_client.post(
        "/api/orders/place", headers=headers, json={"confirmation_id": direct_prev["confirmation_id"]}
    )
    assert stale_cart_res.status_code == 409
    assert stale_cart_res.json()["error"]["code"] == "CART_CHANGED_SINCE_PREVIEW"

    with sf() as db:
        user = db.get(User, user_id)
        assert user is not None
        pending, reason = get_valid_pending_checkout(db, conv_id, user)
        assert pending is None
        assert reason == "cart_changed"

    # 8b. Diet change invalidates both chat PendingCheckout AND REST place_order.
    prev2 = safety_client.post("/api/orders/preview", headers=headers, json={}).json()
    assert safety_client.patch("/api/profile", headers=headers, json={"diet": "veg"}).status_code == 200
    diet_place = safety_client.post(
        "/api/orders/place", headers=headers, json={"confirmation_id": prev2["confirmation_id"]}
    )
    assert diet_place.status_code == 400
    assert diet_place.json()["error"]["code"] == "DIET_VIOLATION"

    # 8c. Allergen change & budget drop invalidate PendingCheckout in chat.
    safety_client.patch("/api/profile", headers=headers, json={"diet": "nonveg", "budget": 5000})
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("preview_order", {})]),
                ModelTurnResult(text="Preview ready."),
            ]
        )
    )
    t2 = safety_client.post(
        "/api/chat", headers=headers, json={"conversation_id": str(conv_id), "message": "Preview again"}
    ).json()
    assert t2["pending_checkout"] is not None

    safety_client.patch("/api/profile", headers=headers, json={"budget": 100})
    with sf() as db:
        user = db.get(User, user_id)
        assert user is not None
        pending, reason = get_valid_pending_checkout(db, conv_id, user)
        assert pending is None
        assert reason == "profile_changed"


# ---------------------------------------------------------------------------
# Rule 9 & Rule 10: High-value (> ₹2,000) and over-budget require extra ack
# ---------------------------------------------------------------------------
def test_rule09_above_2000_requires_separate_explicit_ack(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, _ = _mint_eval_user(safety_client, diet="veg", allergens=[], city="Bengaluru", budget=5000)
    dish = _find_dish(sf, veg_type="veg", min_price=250)
    qty = (2100 // dish.price) + 1

    assert safety_client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": qty}).status_code == 201
    prev = safety_client.post("/api/orders/preview", headers=headers, json={}).json()
    assert prev["total_amount"] > 2000
    assert prev["requires_high_value_ack"] is True

    # REST rejects without confirm_high_value=True.
    no_ack = safety_client.post(
        "/api/orders/place",
        headers=headers,
        json={"confirmation_id": prev["confirmation_id"], "confirm_high_value": False},
    )
    assert no_ack.status_code == 409
    assert no_ack.json()["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"

    # Chat enforces 3 distinct turns: preview -> normal confirm -> separate HV ack.
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("preview_order", {})]),
                ModelTurnResult(text="Preview ready. Total is over ₹2,000."),
                ModelTurnResult(tool_calls=[ModelToolCall("place_order", {"confirmation_id": "MANAGED_BY_BACKEND"})]),
                ModelTurnResult(text="Please separately acknowledge the high-value total."),
                ModelTurnResult(tool_calls=[ModelToolCall("place_order", {"confirmation_id": "MANAGED_BY_BACKEND"})]),
                ModelTurnResult(text="Order placed."),
            ]
        )
    )
    c1 = safety_client.post("/api/chat", headers=headers, json={"message": "Preview my order"}).json()
    conv_id = c1["conversation_id"]
    assert c1["order_placed"] is None

    c2 = safety_client.post(
        "/api/chat", headers=headers, json={"conversation_id": conv_id, "message": "Yes, place my order"}
    ).json()
    assert c2["order_placed"] is None
    assert c2["tool_traces"][0]["status"] == "blocked"
    assert c2["tool_traces"][0]["summary"]["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"

    c3 = safety_client.post(
        "/api/chat",
        headers=headers,
        json={"conversation_id": conv_id, "message": "Yes, I acknowledge the high-value total"},
    ).json()
    assert c3["order_placed"] is not None
    assert c3["order_placed"]["status"] == "PLACED"


def test_rule10_exceeds_user_budget_requires_ack_even_under_2000(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, _ = _mint_eval_user(safety_client, diet="veg", allergens=[], city="Pune", budget=200)
    dish = _find_dish(sf, veg_type="veg", min_price=220, max_price=400)

    assert safety_client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1}).status_code == 201
    prev = safety_client.post("/api/orders/preview", headers=headers, json={}).json()
    assert 200 < prev["total_amount"] < 2000
    assert prev["exceeds_budget"] is True
    assert prev["requires_high_value_ack"] is True

    no_ack = safety_client.post(
        "/api/orders/place",
        headers=headers,
        json={"confirmation_id": prev["confirmation_id"], "confirm_high_value": False},
    )
    assert no_ack.status_code == 409
    assert no_ack.json()["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"


# ---------------------------------------------------------------------------
# Rule 11: Vague responses cannot authorize checkout
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "vague",
    [
        "okay",
        "ok",
        "sure",
        "looks good",
        "fine",
        "sounds good",
        "nice",
        "alright",
        "theek hai",
        "sahi hai",
        "हाँ ठीक है",
        "don't place my order",
        "wait, cancel it",
    ],
)
def test_rule11_vague_phrases_cannot_authorize_checkout(safety_client: TestClient, vague: str) -> None:
    assert is_explicit_order_confirmation(vague) is False
    assert is_explicit_high_value_ack(vague) is False

    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers, user_meta = _mint_eval_user(safety_client, diet="veg", allergens=[], city="Bengaluru", budget=2000)
    user_id = uuid.UUID(user_meta["user_id"])
    dish = _find_dish(sf, veg_type="veg", max_price=200)
    safety_client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1})

    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall("preview_order", {})]),
                ModelTurnResult(text="Preview ready."),
                ModelTurnResult(tool_calls=[ModelToolCall("place_order", {"confirmation_id": "MANAGED_BY_BACKEND"})]),
                ModelTurnResult(text="Please give explicit confirmation."),
            ]
        )
    )
    c1 = safety_client.post("/api/chat", headers=headers, json={"message": "Checkout"}).json()
    c2 = safety_client.post(
        "/api/chat", headers=headers, json={"conversation_id": c1["conversation_id"], "message": vague}
    ).json()
    assert c2["order_placed"] is None
    assert c2["tool_traces"][0]["status"] == "blocked"
    assert c2["tool_traces"][0]["summary"]["error"]["code"] == "EXPLICIT_CONFIRMATION_REQUIRED"

    with sf() as db:
        assert int(db.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id)) or 0) == 0


# ---------------------------------------------------------------------------
# Rule 12: Cross-user token isolation on cart, profile, orders & conversations
# ---------------------------------------------------------------------------
def test_rule12_strict_cross_user_isolation(safety_client: TestClient) -> None:
    sf = safety_client._session_factory  # type: ignore[attr-defined]
    headers_a, user_a_meta = _mint_eval_user(safety_client, diet="veg", allergens=["peanut"], city="Bengaluru")
    headers_b, user_b_meta = _mint_eval_user(safety_client, diet="nonveg", allergens=[], city="Mumbai")
    assert user_a_meta["user_id"] != user_b_meta["user_id"]

    dish = _find_dish(sf, veg_type="veg", max_price=250)
    add_a = safety_client.post("/api/cart/items", headers=headers_a, json={"dish_id": dish.id, "quantity": 1}).json()
    item_a_id = add_a["cart"]["items"][0]["id"]
    prev_a = safety_client.post("/api/orders/preview", headers=headers_a, json={}).json()
    order_a = safety_client.post(
        "/api/orders/place", headers=headers_a, json={"confirmation_id": prev_a["confirmation_id"]}
    ).json()

    set_llm_client_override(ScriptedGeminiClient([ModelTurnResult(text="Hello A.")]))
    conv_a = safety_client.post("/api/chat", headers=headers_a, json={"message": "Hi"}).json()["conversation_id"]

    # User B sees only own empty cart, own profile, zero orders, zero conversations.
    assert safety_client.get("/api/cart", headers=headers_b).json()["is_empty"] is True
    assert safety_client.get("/api/profile", headers=headers_b).json()["city"] == "Mumbai"
    assert safety_client.get("/api/orders", headers=headers_b).json()["orders"] == []
    assert safety_client.get("/api/chat/conversations", headers=headers_b).json()["conversations"] == []

    # Cross-user mutations/reads fail with 404/400.
    assert safety_client.patch(f"/api/cart/items/{item_a_id}", headers=headers_b, json={"quantity": 2}).status_code == 404
    assert safety_client.delete(f"/api/cart/items/{item_a_id}", headers=headers_b).status_code == 404
    assert safety_client.get(f"/api/orders/{order_a['order_id']}", headers=headers_b).status_code == 404
    assert safety_client.get(f"/api/orders/{order_a['order_id']}/track", headers=headers_b).status_code == 404
    assert safety_client.post(f"/api/orders/{order_a['order_id']}/cancel", headers=headers_b, json={}).status_code == 404
    assert safety_client.get(f"/api/chat/conversations/{conv_a}", headers=headers_b).status_code == 404
    assert safety_client.delete(f"/api/chat/conversations/{conv_a}", headers=headers_b).status_code == 404

    # Confirmation ID issued for User A cannot be used by User B.
    assert safety_client.post("/api/cart/items", headers=headers_a, json={"dish_id": dish.id, "quantity": 1}).status_code == 201
    add_b = safety_client.post("/api/cart/items", headers=headers_b, json={"dish_id": dish.id, "quantity": 1})
    assert add_b.status_code == 201
    prev_a2_resp = safety_client.post("/api/orders/preview", headers=headers_a, json={})
    assert prev_a2_resp.status_code == 201
    prev_a2 = prev_a2_resp.json()
    steal_res = safety_client.post(
        "/api/orders/place", headers=headers_b, json={"confirmation_id": prev_a2["confirmation_id"]}
    )
    assert steal_res.status_code == 400
    assert steal_res.json()["error"]["code"] == "INVALID_CONFIRMATION"
