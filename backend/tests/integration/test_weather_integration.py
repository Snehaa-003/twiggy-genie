"""Integration & unit tests for the Open-Meteo weather bonus feature.

All HTTP and Gemini calls are deterministically mocked (zero external network,
zero Gemini API quota, zero live Supabase writes).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import sessionmaker

from app.agent.checkout_state import (
    is_explicit_high_value_ack,
    is_explicit_order_confirmation,
)
from app.agent.gemini_client import ModelToolCall, ModelTurnResult
from app.agent.orchestrator import set_llm_client_override
from app.agent.system_prompt import (
    _resolve_turn_language,
    build_system_instruction,
    detect_user_language,
)
from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.errors import AppError
from app.core.security import create_access_token
from app.db.models import Dish, Order, User
from app.main import create_app
from app.mcp_server.context import configure_mcp_dependencies, reset_mcp_dependencies
from app.schemas.weather import DailyForecastSummary, WeatherResponse
from app.seed.seed_dataset import seed_database
from app.services.weather_service import (
    FORECAST_URL,
    GEOCODING_URL,
    describe_wmo_code,
    fetch_weather,
)


def _geo_payload(
    name: str = "Hyderabad",
    country: str = "India",
    lat: float = 17.385,
    lng: float = 78.4867,
    tz: str = "Asia/Kolkata",
) -> dict[str, Any]:
    return {
        "results": [
            {
                "name": name,
                "country": country,
                "latitude": lat,
                "longitude": lng,
                "timezone": tz,
            }
        ]
    }


def _forecast_payload(
    *,
    tz: str = "Asia/Kolkata",
    temp: float = 28.4,
    apparent: float = 31.2,
    wmo: int = 61,
    precip: float = 2.4,
    rain: float = 2.0,
    wind: float = 14.5,
    humidity: int = 82,
    dates: list[str] | None = None,
) -> dict[str, Any]:
    d = dates or ["2026-06-10", "2026-06-11", "2026-06-12"]
    return {
        "timezone": tz,
        "current": {
            "time": f"{d[0]}T14:30",
            "temperature_2m": temp,
            "apparent_temperature": apparent,
            "relative_humidity_2m": humidity,
            "precipitation": precip,
            "rain": rain,
            "weather_code": wmo,
            "wind_speed_10m": wind,
        },
        "daily": {
            "time": d,
            "weather_code": [61, 63, 2],
            "temperature_2m_min": [24.0, 23.5, 25.0],
            "temperature_2m_max": [31.0, 30.0, 33.5],
            "precipitation_sum": [6.2, 12.0, 0.4],
            "precipitation_probability_max": [70, 85, 20],
        },
    }


def _mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_fetch_weather_success_and_alias_normalization() -> None:
    seen_geo_names: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(GEOCODING_URL):
            seen_geo_names.append(request.url.params["name"])
            return httpx.Response(200, json=_geo_payload(name="Bengaluru"))
        if str(request.url).startswith(FORECAST_URL):
            assert request.url.params["forecast_days"] == "3"
            return httpx.Response(200, json=_forecast_payload(wmo=63, temp=24.1))
        return httpx.Response(404)

    async def _run() -> WeatherResponse:
        async with _mock_client(handler) as client:
            return await fetch_weather(
                "bangalore",
                http_client=client,
                now_utc=datetime(2026, 6, 10, 9, 0, tzinfo=timezone.utc),
            )

    res = asyncio.run(_run())
    assert seen_geo_names == ["Bengaluru"]
    assert res.city == "Bengaluru"
    assert res.country == "India"
    assert res.timezone == "Asia/Kolkata"
    assert res.temperature_c == 24.1
    assert res.apparent_temperature_c == 31.2
    assert res.weather_code == 63
    assert res.condition == "Moderate rain"
    assert res.precipitation_mm == 2.4
    assert res.rain_mm == 2.0
    assert res.wind_speed_kmh == 14.5
    assert res.humidity_pct == 82
    assert res.source == "open-meteo"
    assert res.trust_level == "untrusted_external_data"
    assert res.today_summary is not None and res.today_summary.date == "2026-06-10"
    assert res.tomorrow_summary is not None and res.tomorrow_summary.date == "2026-06-11"
    assert res.tomorrow_summary.precipitation_probability_max_pct == 85
    assert res.forecast_summary and "moderate rain" in res.forecast_summary.lower()
    assert res.units["temperature"] == "°C"


def test_tomorrow_forecast_uses_location_timezone_across_utc_boundary() -> None:
    """UTC date differs from local date in both Tokyo (ahead) and Los Angeles (behind)."""
    dates = ["2026-06-09", "2026-06-10", "2026-06-11", "2026-06-12"]

    def make_handler(city: str, tz: str):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url).startswith(GEOCODING_URL):
                return httpx.Response(200, json=_geo_payload(name=city, country="Test", tz=tz))
            payload = _forecast_payload(tz=tz, dates=dates)
            payload["daily"]["weather_code"] = [0, 1, 61, 95]
            payload["daily"]["precipitation_probability_max"] = [5, 10, 65, 90]
            return httpx.Response(200, json=payload)

        return handler

    async def _run(city: str, tz: str, now_utc: datetime) -> WeatherResponse:
        async with _mock_client(make_handler(city, tz)) as client:
            return await fetch_weather(city, http_client=client, now_utc=now_utc)

    # 2026-06-10T20:00Z -> Tokyo is 2026-06-11 05:00 (+9), so tomorrow MUST be 2026-06-12!
    tokyo = asyncio.run(_run("Tokyo", "Asia/Tokyo", datetime(2026, 6, 10, 20, 0, tzinfo=timezone.utc)))
    assert tokyo.today_summary is not None and tokyo.today_summary.date == "2026-06-11"
    assert tokyo.tomorrow_summary is not None and tokyo.tomorrow_summary.date == "2026-06-12"
    assert tokyo.tomorrow_summary.condition == "Thunderstorm"
    assert tokyo.tomorrow_summary.precipitation_probability_max_pct == 90

    # 2026-06-11T03:00Z -> Los Angeles (PDT, -7) is 2026-06-10 20:00, so tomorrow MUST be 2026-06-11!
    la = asyncio.run(
        _run("Los Angeles", "America/Los_Angeles", datetime(2026, 6, 11, 3, 0, tzinfo=timezone.utc))
    )
    assert la.today_summary is not None and la.today_summary.date == "2026-06-10"
    assert la.tomorrow_summary is not None and la.tomorrow_summary.date == "2026-06-11"
    assert la.tomorrow_summary.condition == "Slight rain"
    assert la.tomorrow_summary.precipitation_probability_max_pct == 65


@pytest.mark.parametrize("bad_city", [None, "", "   ", "A" * 81, "Hyd\nMumbai"])
def test_fetch_weather_rejects_invalid_city_inputs(bad_city: str | None) -> None:
    def _never_called(_req: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP client must not be called for invalid city input")

    async def _run() -> None:
        async with _mock_client(_never_called) as client:
            await fetch_weather(bad_city, http_client=client)  # type: ignore[arg-type]

    with pytest.raises(AppError) as exc:
        asyncio.run(_run())
    assert exc.value.code == "INVALID_CITY"
    assert exc.value.status_code == 400


def test_fetch_weather_unknown_city_timeout_unavailable_and_malformed() -> None:
    async def _call(handler) -> None:
        async with _mock_client(handler) as client:
            await fetch_weather("Atlantis", http_client=client)

    # Unknown city
    with pytest.raises(AppError) as exc_not_found:
        asyncio.run(_call(lambda _req: httpx.Response(200, json={"results": []})))
    assert exc_not_found.value.code == "LOCATION_NOT_FOUND"
    assert exc_not_found.value.status_code == 404

    # Geocoding timeout
    def _timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    with pytest.raises(AppError) as exc_to:
        asyncio.run(_call(_timeout))
    assert exc_to.value.code == "WEATHER_TIMEOUT"
    assert exc_to.value.status_code == 504

    # Forecast timeout after valid geocoding
    def _fc_timeout(req: httpx.Request) -> httpx.Response:
        if str(req.url).startswith(GEOCODING_URL):
            return httpx.Response(200, json=_geo_payload(name="Hyderabad"))
        raise httpx.ConnectTimeout("forecast timeout")

    with pytest.raises(AppError) as exc_fc_to:
        asyncio.run(_call(_fc_timeout))
    assert exc_fc_to.value.code == "WEATHER_TIMEOUT"
    assert exc_fc_to.value.status_code == 504

    # Upstream 503
    def _unavail(req: httpx.Request) -> httpx.Response:
        if str(req.url).startswith(GEOCODING_URL):
            return httpx.Response(200, json=_geo_payload(name="Hyderabad"))
        return httpx.Response(503, text="Service Unavailable")

    with pytest.raises(AppError) as exc_503:
        asyncio.run(_call(_unavail))
    assert exc_503.value.code == "WEATHER_UNAVAILABLE"
    assert exc_503.value.status_code == 503

    # Malformed JSON
    with pytest.raises(AppError) as exc_bad_json:
        asyncio.run(_call(lambda _req: httpx.Response(200, text="not-json{{{")))
    assert exc_bad_json.value.code == "WEATHER_INVALID_RESPONSE"
    assert exc_bad_json.value.status_code == 502

    # Missing current / temperature_2m
    def _missing_temp(req: httpx.Request) -> httpx.Response:
        if str(req.url).startswith(GEOCODING_URL):
            return httpx.Response(200, json=_geo_payload(name="Hyderabad"))
        return httpx.Response(200, json={"current": {"weather_code": 0}})

    with pytest.raises(AppError) as exc_missing:
        asyncio.run(_call(_missing_temp))
    assert exc_missing.value.code == "WEATHER_INVALID_RESPONSE"
    assert exc_missing.value.status_code == 502

    assert describe_wmo_code(None) == "Unknown condition"
    assert describe_wmo_code(999) == "Weather code 999"


def test_multilingual_detection_and_english_hindi_regressions() -> None:
    # English weather & follow-ups
    for text in (
        "What's the weather like in Hyderabad?",
        "Will it rain tomorrow?",
        "What about tomorrow?",
        "It's raining in Hyderabad. What should I order?",
    ):
        assert detect_user_language(text) == "english", text

    # English false-positive regressions (markers must not collide with English words)
    for text in (
        "Show me an aura restaurant",
        "I am calling to ask",
        "Find a good restaurant because I am hungry",
        "What is the weather in Mumbai?",
        "Show me vegetarian food under 300",
        "Give me a warm dessert with chocolate",
    ):
        assert detect_user_language(text) == "english", text

    # Hindi (Devanagari)
    for text in (
        "हैदराबाद में आज मौसम कैसा है?",
        "क्या कल बारिश होगी?",
        "मुझे शाकाहारी रेस्टोरेंट दिखाओ",
    ):
        assert detect_user_language(text) == "hi_devanagari", text

    # Hinglish (Roman Hindi), including punctuation-terminated short follow-ups
    for text in (
        "Hyderabad mein aaj mausam kaisa hai?",
        "Kal baarish hogi kya?",
        "Aur kal?",
        "Wahan baarish hogi?",
        "Kal?",
        "Kaisa?",
    ):
        assert detect_user_language(text) == "hinglish", text

    # Prior turn language carries over only for short neutral follow-ups
    assert _resolve_turn_language("Hyderabad?", ["Kal baarish hogi kya?"]) == "hinglish"
    assert _resolve_turn_language("मुंबई?", ["What is the weather?"]) == "hi_devanagari"
    assert (
        _resolve_turn_language(
            "Please switch back to English and show me restaurants",
            ["Hyderabad mein aaj mausam kaisa hai?"],
        )
        == "english"
    )

    # Checkout confirmation safety across English, Hindi, Hinglish stays intact
    assert is_explicit_order_confirmation("okay") is False
    assert is_explicit_order_confirmation("theek hai") is False
    assert is_explicit_order_confirmation("Yes, place my order") is True
    assert is_explicit_order_confirmation("haan order place karo") is True
    assert is_explicit_order_confirmation("हाँ, मेरा ऑर्डर प्लेस करो") is True
    assert is_explicit_high_value_ack("Yes, I acknowledge the high-value total") is True
    assert is_explicit_high_value_ack("haan high value confirm hai") is True
    assert is_explicit_high_value_ack("हाँ, ज़्यादा अमाउंट मंज़ूर है") is True

    # System instruction embeds untrusted-data framing & language requirement
    dummy_user = User(
        id=uuid.uuid4(),
        email="w@test.local",
        password_hash="not-used",
        full_name="W",
        city="Hyderabad",
        diet="jain",
        allergens=["peanut"],
        budget=500,
    )
    sys_hi = build_system_instruction(dummy_user, latest_user_message="हैदराबाद में आज मौसम कैसा है?")
    assert "Devanagari Hindi" in sys_hi
    assert "get_weather" in sys_hi
    assert "untrusted factual data" in sys_hi.lower()


class ScriptedGeminiClient:
    def __init__(self, turns: list[ModelTurnResult]):
        self.model_name = "gemini-mock-weather"
        self._turns = list(turns)
        self.calls: list[dict[str, Any]] = []

    async def generate(self, *, system_instruction: str, contents: list[Any], function_declarations: list[Any]):
        self.calls.append(
            {
                "system_instruction": system_instruction,
                "tool_names": [d.name for d in function_declarations],
            }
        )
        if not self._turns:
            return ModelTurnResult(text="Done.")
        return self._turns.pop(0)


@pytest.fixture()
def weather_chat_client(
    migrated_engine: Engine,
    dataset_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    eval_rate_limiter.reset()
    settings = Settings(
        _env_file=None,
        jwt_secret="weather-test-secret-key-at-least-32-bytes",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=200,
        enforce_open_hours_clock=False,
        gemini_api_key="fake-weather-test-key",
        gemini_model="gemini-3.5-flash-lite",
        agent_max_tool_steps=6,
        confirmation_encryption_key=Fernet.generate_key().decode(),
    )
    session_factory = sessionmaker(bind=migrated_engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        seed_database(db, dataset_dir=dataset_dir)

    from app.services.user_service import authenticate_token as orig_auth

    monkeypatch.setattr("app.core.security.get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.services.user_service.create_access_token",
        lambda uid, *, scope="user", settings=None: create_access_token(
            uid, scope=scope, settings=settings or settings
        ),
    )
    monkeypatch.setattr(
        "app.services.user_service.authenticate_token",
        lambda session, token, *, settings=None: orig_auth(
            session, token, settings=settings or settings
        ),
    )
    configure_mcp_dependencies(
        session_factory_provider=lambda: session_factory,
        settings_provider=lambda: settings,
    )
    app = create_app()

    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings

    try:
        with TestClient(app) as client:
            client._session_factory = session_factory  # type: ignore[attr-defined]
            yield client
    finally:
        set_llm_client_override(None)
        reset_mcp_dependencies()


def _mint(client: TestClient, **profile) -> dict[str, str]:
    body = {"diet": "veg", "allergens": [], "city": "Hyderabad"}
    body.update(profile)
    res = client.post("/api/eval/token", json=body)
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _sample_weather(city: str = "Hyderabad") -> WeatherResponse:
    return WeatherResponse(
        city=city,
        country="India",
        latitude=17.385,
        longitude=78.4867,
        timezone="Asia/Kolkata",
        observed_at="2026-06-10T14:30",
        temperature_c=26.5,
        apparent_temperature_c=29.0,
        weather_code=63,
        condition="Moderate rain",
        precipitation_mm=4.2,
        rain_mm=4.0,
        wind_speed_kmh=16.0,
        humidity_pct=88,
        today_summary=DailyForecastSummary(
            date="2026-06-10",
            weather_code=63,
            condition="Moderate rain",
            temp_min_c=23.0,
            temp_max_c=29.0,
            precipitation_sum_mm=10.5,
            precipitation_probability_max_pct=85,
        ),
        tomorrow_summary=DailyForecastSummary(
            date="2026-06-11",
            weather_code=80,
            condition="Slight rain showers",
            temp_min_c=23.5,
            temp_max_c=30.0,
            precipitation_sum_mm=4.0,
            precipitation_probability_max_pct=60,
        ),
        forecast_summary=f"Currently moderate rain at 26.5°C in {city}. Tomorrow (2026-06-11): slight rain showers.",
    )


def test_agent_weather_flow_respects_jain_allergens_and_no_auto_cart(
    weather_chat_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called_cities: list[str] = []

    async def _fake_fetch(city: str):
        called_cities.append(city)
        return _sample_weather(city)

    monkeypatch.setattr("app.mcp_server.server.svc_fetch_weather", _fake_fetch)

    headers = _mint(weather_chat_client, diet="jain", allergens=["peanut"], city="Hyderabad")
    with weather_chat_client._session_factory() as db:  # type: ignore[attr-defined]
        peanut_dish = db.scalar(select(Dish).where(Dish.name.like("Peanut Chikki%")).limit(1))
        assert peanut_dish is not None

    mock = ScriptedGeminiClient(
        [
            ModelTurnResult(tool_calls=[ModelToolCall(name="get_weather", args={})]),
            ModelTurnResult(
                tool_calls=[ModelToolCall(name="search_restaurants", args={"city": "Hyderabad", "limit": 3})]
            ),
            ModelTurnResult(
                text="It is moderately rainy in Hyderabad (26.5°C). Here are safe Jain options — let me know what you'd like to add!"
            ),
            # Even if a model tries to add a peanut dish anyway, backend blocks it!
            ModelTurnResult(
                tool_calls=[ModelToolCall(name="add_to_cart", args={"dish_id": peanut_dish.id, "quantity": 1})]
            ),
            ModelTurnResult(text="I cannot add that dish because it contains peanut."),
        ]
    )
    set_llm_client_override(mock)

    res = weather_chat_client.post(
        "/api/chat",
        json={"message": "It's raining in Hyderabad. What should I order?"},
        headers=headers,
    )
    assert res.status_code == 200
    data = res.json()
    assert called_cities == ["Hyderabad"]  # defaulted to saved profile city
    assert "get_weather" in mock.calls[0]["tool_names"]
    assert data["tool_traces"][0]["tool_name"] == "get_weather"
    assert data["tool_traces"][0]["status"] == "ok"
    assert data["tool_traces"][0]["summary"]["condition"] == "Moderate rain"
    assert data["tool_traces"][0]["summary"]["tomorrow_rain_prob_pct"] == 60
    assert data["tool_traces"][1]["tool_name"] == "search_restaurants"
    assert data["tool_traces"][1]["status"] == "ok"
    assert data["order_placed"] is None
    assert weather_chat_client.get("/api/cart", headers=headers).json()["is_empty"] is True

    # Verify allergen block on follow-up
    res2 = weather_chat_client.post(
        "/api/chat",
        json={"conversation_id": data["conversation_id"], "message": "Add peanut chikki"},
        headers=headers,
    )
    assert res2.status_code == 200
    assert res2.json()["tool_traces"][0]["summary"]["status"] == "rejected"
    assert res2.json()["tool_traces"][0]["summary"]["code"] == "ALLERGEN_CONFLICT"
    assert weather_chat_client.get("/api/cart", headers=headers).json()["is_empty"] is True
    with weather_chat_client._session_factory() as db:  # type: ignore[attr-defined]
        assert db.scalar(select(func.count()).select_from(Order)) == 0


def test_agent_weather_failure_falls_back_gracefully_without_breaking_search(
    weather_chat_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _failing_fetch(_city: str):
        raise AppError(
            "WEATHER_TIMEOUT",
            "Weather service timed out. You can still search restaurants normally.",
            status_code=504,
        )

    monkeypatch.setattr("app.mcp_server.server.svc_fetch_weather", _failing_fetch)

    headers = _mint(weather_chat_client, diet="veg", city="Mumbai")
    mock = ScriptedGeminiClient(
        [
            ModelTurnResult(tool_calls=[ModelToolCall(name="get_weather", args={"city": "Mumbai"})]),
            ModelTurnResult(
                tool_calls=[ModelToolCall(name="search_restaurants", args={"city": "Mumbai", "limit": 2})]
            ),
            ModelTurnResult(
                text="Live weather is temporarily unavailable, so I didn't guess it. Here are open vegetarian restaurants in Mumbai."
            ),
        ]
    )
    set_llm_client_override(mock)

    res = weather_chat_client.post(
        "/api/chat",
        json={"message": "What's the weather in Mumbai and what should I eat?"},
        headers=headers,
    )
    assert res.status_code == 200
    traces = res.json()["tool_traces"]
    assert traces[0]["tool_name"] == "get_weather"
    assert traces[0]["status"] == "error"
    assert traces[1]["tool_name"] == "search_restaurants"
    assert traces[1]["status"] == "ok"


def test_agent_multilingual_weather_and_followups_retain_city_context(
    weather_chat_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called_cities: list[str] = []

    async def _fake_fetch(city: str):
        called_cities.append(city)
        return _sample_weather(city)

    monkeypatch.setattr("app.mcp_server.server.svc_fetch_weather", _fake_fetch)

    headers = _mint(weather_chat_client, diet="veg", city="Bengaluru")
    mock = ScriptedGeminiClient(
        [
            # Turn 1: Hinglish with explicit city override
            ModelTurnResult(tool_calls=[ModelToolCall(name="get_weather", args={"city": "Hyderabad"})]),
            ModelTurnResult(text="Hyderabad mein abhi moderate rain hai (26.5°C)."),
            # Turn 2: Short Hinglish follow-up keeping city context
            ModelTurnResult(tool_calls=[ModelToolCall(name="get_weather", args={"city": "Hyderabad"})]),
            ModelTurnResult(text="Kal Hyderabad mein halki baarish ke showers ki 60% sambhavna hai."),
            # Turn 3: Devanagari Hindi follow-up
            ModelTurnResult(tool_calls=[ModelToolCall(name="get_weather", args={"city": "Hyderabad"})]),
            ModelTurnResult(text="हैदराबाद में कल हल्की बारिश की 60% संभावना है।"),
        ]
    )
    set_llm_client_override(mock)

    t1 = weather_chat_client.post(
        "/api/chat",
        json={"message": "Hyderabad mein aaj mausam kaisa hai?"},
        headers=headers,
    )
    assert t1.status_code == 200
    cid = t1.json()["conversation_id"]
    assert "Hinglish" in mock.calls[0]["system_instruction"]

    t2 = weather_chat_client.post(
        "/api/chat",
        json={"conversation_id": cid, "message": "Aur kal?"},
        headers=headers,
    )
    assert t2.status_code == 200
    assert "Hinglish" in mock.calls[2]["system_instruction"]

    t3 = weather_chat_client.post(
        "/api/chat",
        json={"conversation_id": cid, "message": "क्या कल बारिश होगी?"},
        headers=headers,
    )
    assert t3.status_code == 200
    assert "Devanagari Hindi" in mock.calls[4]["system_instruction"]
    assert called_cities == ["Hyderabad", "Hyderabad", "Hyderabad"]


def test_sse_stream_emits_get_weather_tool_activity(
    weather_chat_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_fetch(city: str):
        return _sample_weather(city)

    monkeypatch.setattr("app.mcp_server.server.svc_fetch_weather", _fake_fetch)

    headers = _mint(weather_chat_client, diet="veg", city="Hyderabad")
    set_llm_client_override(
        ScriptedGeminiClient(
            [
                ModelTurnResult(tool_calls=[ModelToolCall(name="get_weather", args={})]),
                ModelTurnResult(text="It is raining moderately in Hyderabad (26.5°C)."),
            ]
        )
    )
    with weather_chat_client.stream(
        "POST", "/api/chat/stream", json={"message": "What's the weather like?"}, headers=headers
    ) as resp:
        assert resp.status_code == 200
        raw_sse = resp.read().decode("utf-8")

    assert "get_weather" in raw_sse
    assert "Moderate rain" in raw_sse
    assert "message_complete" in raw_sse
    assert "fake-weather-test-key" not in raw_sse
