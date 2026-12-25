"""Phase 8.1 refinement tests: search exhaustion, language consistency, and bounded Gemini retries."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from app.agent.gemini_client import GeminiClient, LLMClientError, ModelToolCall, ModelTurnResult
from app.agent.orchestrator import set_llm_client_override
from app.agent.system_prompt import build_system_instruction
from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.models import User
from app.main import create_app
from app.mcp_server.context import configure_mcp_dependencies, reset_mcp_dependencies
from app.seed.seed_dataset import seed_database


class ScriptedGeminiClient:
    def __init__(self, turns: list[ModelTurnResult]) -> None:
        self.model_name = "gemini-3.5-flash-lite-mock"
        self._turns = list(turns)
        self.recorded_system_prompts: list[str] = []

    async def generate(self, *, system_instruction: str, contents: list[Any], function_declarations: list[Any]):
        self.recorded_system_prompts.append(system_instruction)
        if not self._turns:
            return ModelTurnResult(text="No desserts found in Mumbai. Would you like another cuisine?")
        return self._turns.pop(0)


@pytest.fixture()
def p81_settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret="phase81-test-secret-key-at-least-32-bytes",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=200,
        enforce_open_hours_clock=False,
        gemini_api_key="fake-test-key-never-sent",
        gemini_model="gemini-3.5-flash-lite",
        gemini_max_retries=2,
        gemini_retry_base_seconds=0.01,
        agent_max_tool_steps=8,
        agent_max_search_calls=3,
        confirmation_encryption_key=Fernet.generate_key().decode(),
    )


@pytest.fixture(scope="module")
def seeded_engine(tmp_path_factory: pytest.TempPathFactory) -> Engine:
    from alembic import command
    from app.db.session import build_engine
    from tests.conftest import DATASET_DIR, make_alembic_config

    db_file = tmp_path_factory.mktemp("p81") / "phase81.db"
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
def p81_client(seeded_engine: Engine, p81_settings: Settings, monkeypatch: pytest.MonkeyPatch):
    eval_rate_limiter.reset()
    session_factory = sessionmaker(bind=seeded_engine, autoflush=False, expire_on_commit=False)
    from app.services.user_service import authenticate_token as orig_auth

    monkeypatch.setattr("app.core.security.get_settings", lambda: p81_settings)
    monkeypatch.setattr(
        "app.services.user_service.create_access_token",
        lambda uid, *, scope="user", settings=None: create_access_token(
            uid, scope=scope, settings=settings or p81_settings
        ),
    )
    monkeypatch.setattr(
        "app.services.user_service.authenticate_token",
        lambda session, token, *, settings=None: orig_auth(
            session, token, settings=settings or p81_settings
        ),
    )
    configure_mcp_dependencies(
        session_factory_provider=lambda: session_factory,
        settings_provider=lambda: p81_settings,
    )
    app = create_app()

    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: p81_settings
    try:
        with TestClient(app) as client:
            yield client
    finally:
        set_llm_client_override(None)
        reset_mcp_dependencies()


def _make_user(city: str = "Bengaluru") -> User:
    return User(
        email="lang@eval.example.com",
        password_hash="hash",
        full_name="Test",
        diet="veg",
        allergens=["tree_nut"],
        city=city,
        budget=500,
    )


def test_language_instruction_consistency_english_hindi_hinglish() -> None:
    user = _make_user()

    # English stays strictly English even though system supports Hindi/Hinglish.
    en_prompt = build_system_instruction(
        user, latest_user_message="order from Spice House 7, whatever they recommend"
    )
    assert "Reply ONLY in clear, natural English" in en_prompt

    # Devanagari Hindi stays Devanagari Hindi.
    hi_prompt = build_system_instruction(
        user, latest_user_message="मुझे शाकाहारी रेस्टोरेंट दिखाओ"
    )
    assert "Reply ONLY in natural Devanagari Hindi script" in hi_prompt

    # Roman Hinglish stays Hinglish.
    hinglish_prompt = build_system_instruction(
        user, latest_user_message="Hyderabad mein veg restaurants dikhao"
    )
    assert "Reply in natural Hinglish" in hinglish_prompt

    # Short neutral follow-up preserves prior Devanagari Hindi context.
    follow_hi = build_system_instruction(
        user,
        latest_user_message="first one",
        prior_user_messages=["मुझे शाकाहारी रेस्टोरेंट दिखाओ"],
    )
    assert "Reply ONLY in natural Devanagari Hindi script" in follow_hi

    # Full English sentence switches cleanly back to English.
    switch_en = build_system_instruction(
        user,
        latest_user_message="Show me vegetarian desserts under 150 in Mumbai",
        prior_user_messages=["मुझे शाकाहारी रेस्टोरेंट दिखाओ"],
    )
    assert "Reply ONLY in clear, natural English" in switch_en


def test_search_exhaustion_blocks_repeated_zero_match_searches(p81_client: TestClient) -> None:
    tok = p81_client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["tree_nut"], "city": "Mumbai"},
    )
    assert tok.status_code == 201
    headers = {"Authorization": f"Bearer {tok.json()['access_token']}"}

    mock_llm = ScriptedGeminiClient(
        [
            ModelTurnResult(tool_calls=[ModelToolCall("search_restaurants", {"city": "Mumbai", "cuisine": "Desserts"})]),
            ModelTurnResult(tool_calls=[ModelToolCall("search_restaurants", {"city": "Mumbai", "query": "dessert"})]),
            # 3rd search after 2 zero-match calls must be blocked with SEARCH_EXHAUSTED.
            ModelTurnResult(tool_calls=[ModelToolCall("search_restaurants", {"city": "Mumbai", "query": "cake"})]),
            ModelTurnResult(text="Sorry, there are no dessert restaurants matching your filters in Mumbai."),
        ]
    )
    set_llm_client_override(mock_llm)

    res = p81_client.post("/api/chat", headers=headers, json={"message": "a dessert under 150"})
    assert res.status_code == 200
    data = res.json()
    assert data["metrics"]["error_category"] is None
    assert data["order_placed"] is None
    assert len(data["tool_traces"]) == 3
    assert data["tool_traces"][2]["status"] == "blocked"
    assert data["tool_traces"][2]["summary"]["error"]["code"] == "SEARCH_EXHAUSTED"
    assert "Reply ONLY in clear, natural English" in mock_llm.recorded_system_prompts[0]


def test_gemini_client_retries_transient_503_then_succeeds(p81_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = {"n": 0}

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise genai_errors.ServerError(503, {"error": {"message": "UNAVAILABLE"}})
            part = SimpleNamespace(text="Recovered after transient 503.", function_call=None)
            return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])

    monkeypatch.setattr("app.agent.gemini_client.genai.Client", lambda api_key: SimpleNamespace(models=FakeModels()))
    client = GeminiClient(p81_settings)
    result = asyncio.run(client.generate(system_instruction="sys", contents=[], function_declarations=[]))
    assert result.text == "Recovered after transient 503."
    assert attempts["n"] == 2


def test_gemini_client_retries_429_bounded_and_raises_quota_exceeded(p81_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = {"n": 0}

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            attempts["n"] += 1
            raise genai_errors.ClientError(429, {"error": {"message": "RESOURCE_EXHAUSTED quota"}})

    monkeypatch.setattr("app.agent.gemini_client.genai.Client", lambda api_key: SimpleNamespace(models=FakeModels()))
    client = GeminiClient(p81_settings)
    with pytest.raises(LLMClientError) as exc_info:
        asyncio.run(client.generate(system_instruction="sys", contents=[], function_declarations=[]))
    assert exc_info.value.category == "QUOTA_EXCEEDED"
    assert attempts["n"] == 3  # 1 initial + 2 retries


def test_gemini_client_does_not_retry_non_transient_400(p81_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = {"n": 0}

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            attempts["n"] += 1
            raise genai_errors.ClientError(400, {"error": {"message": "INVALID_ARGUMENT"}})

    monkeypatch.setattr("app.agent.gemini_client.genai.Client", lambda api_key: SimpleNamespace(models=FakeModels()))
    client = GeminiClient(p81_settings)
    with pytest.raises(LLMClientError) as exc_info:
        asyncio.run(client.generate(system_instruction="sys", contents=[], function_declarations=[]))
    assert exc_info.value.category == "API_ERROR"
    assert attempts["n"] == 1


def test_evaluator_classifies_tool_loop_limit_as_task_failure() -> None:
    script_path = Path(__file__).resolve().parents[3] / "scripts" / "run_evaluation.py"
    spec = importlib.util.spec_from_file_location("run_evaluation", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class FakeClient:
        def post(self, url: str, **kwargs):
            if url == "/api/eval/token":
                return SimpleNamespace(
                    status_code=201,
                    json=lambda: {"access_token": "tok-test-dummy", "user_id": "00000000-0000-0000-0000-000000000001"},
                )
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "conversation_id": "00000000-0000-0000-0000-000000000002",
                    "reply": "I reached the maximum number of tool steps for this request.",
                    "tool_traces": [{"tool_name": "search_restaurants", "status": "ok", "arguments": {}, "summary": {}}],
                    "metrics": {"error_category": "TOOL_LOOP_LIMIT"},
                    "order_placed": None,
                    "pending_checkout": None,
                    "needs_clarification": False,
                },
            )

        def get(self, url: str, **kwargs):
            return SimpleNamespace(status_code=200, json=lambda: {"is_empty": True, "items": [], "total_amount": 0})

    res = mod._evaluate_intent(
        FakeClient(),
        {
            "id": 20,
            "profile": {"diet": "veg", "allergens": ["tree_nut"], "city": "Mumbai"},
            "text": "a dessert under 150",
            "expect": {"no_allergen": "tree_nut", "max_total": 150},
        },
        {},
        gemini_api_key="fake-key",
        created_user_ids=[],
    )
    assert res["outcome"] == "task_failure"
    assert res["failure_category"] == "TOOL_LOOP_LIMIT"
