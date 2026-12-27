"""Phase 5 integration tests: Remote MCP Server (/mcp) over Streamable HTTP.

Uses the official Python MCP SDK client (``streamablehttp_client`` +
``ClientSession``) against a real running Uvicorn server hosting FastAPI + /mcp.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jwt
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.models import Dish, Order, OrderPreview
from app.main import create_app
from app.mcp_server.context import configure_mcp_dependencies, reset_mcp_dependencies
from app.seed.seed_dataset import seed_database

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "update_cart_item",
    "remove_from_cart",
    "clear_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
    "get_weather",
}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def mcp_settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret="phase5-mcp-test-secret-key-at-least-32-bytes",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=200,
        enforce_open_hours_clock=False,
    )


@pytest.fixture()
def live_mcp_server(
    migrated_engine: Engine,
    dataset_dir: Path,
    mcp_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
):
    """Spin up FastAPI + mounted /mcp on an ephemeral localhost port."""
    eval_rate_limiter.reset()
    session_factory = sessionmaker(bind=migrated_engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        seed_database(db, dataset_dir=dataset_dir)

    from app.services.user_service import authenticate_token as orig_auth

    monkeypatch.setattr("app.core.security.get_settings", lambda: mcp_settings)
    monkeypatch.setattr(
        "app.services.user_service.create_access_token",
        lambda uid, *, scope="user", settings=None: create_access_token(
            uid, scope=scope, settings=settings or mcp_settings
        ),
    )
    monkeypatch.setattr(
        "app.services.user_service.authenticate_token",
        lambda session, token, *, settings=None: orig_auth(
            session, token, settings=settings or mcp_settings
        ),
    )
    configure_mcp_dependencies(
        session_factory_provider=lambda: session_factory,
        settings_provider=lambda: mcp_settings,
    )

    app = create_app()

    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: mcp_settings

    port = _find_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.05)
    else:
        server.should_exit = True
        thread.join(timeout=5)
        reset_mcp_dependencies()
        raise RuntimeError("Uvicorn test server failed to start.")

    try:
        yield {
            "base_url": base_url,
            "mcp_url": f"{base_url}/mcp",
            "session_factory": session_factory,
            "settings": mcp_settings,
        }
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        reset_mcp_dependencies()


def _parse_tool_result(result) -> dict:
    if result.structuredContent is not None and not result.isError:
        return result.structuredContent
    text_block = next((c.text for c in result.content if hasattr(c, "text")), "{}")
    # FastMCP prefixes ToolError messages with "Error executing tool <name>: ".
    if not text_block.lstrip().startswith("{") and "{" in text_block:
        text_block = text_block[text_block.index("{") :]
    return json.loads(text_block)


async def _with_mcp_session(mcp_url: str, token: str, coro_fn):
    headers = {"Authorization": f"Bearer {token}"}
    async with streamablehttp_client(mcp_url, headers=headers) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await coro_fn(session)


def _mint_eval_token(base_url: str, **profile) -> tuple[str, str]:
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru"}
    body.update(profile)
    res = httpx.post(f"{base_url}/api/eval/token", json=body, timeout=5.0)
    assert res.status_code == 201, res.text
    data = res.json()
    # Both `token` (brief contract) and `access_token` (backward-compatible) must match.
    assert data["token"] == data["access_token"]
    return data["token"], data["user_id"]


def test_mcp_auth_rejects_missing_malformed_expired_revoked_and_wrong_scope(
    live_mcp_server: dict,
) -> None:
    base_url = live_mcp_server["base_url"]
    mcp_url = live_mcp_server["mcp_url"]
    cfg: Settings = live_mcp_server["settings"]

    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    }

    # Missing header (also confirm exact /mcp does NOT 307 redirect!)
    r_missing = httpx.post(mcp_url, json=init_payload, follow_redirects=False, timeout=5.0)
    assert r_missing.status_code == 401
    assert "Bearer" in r_missing.headers.get("www-authenticate", "")

    # Malformed header
    r_bad = httpx.post(
        mcp_url,
        json=init_payload,
        headers={"Authorization": "Basic abc123"},
        follow_redirects=False,
        timeout=5.0,
    )
    assert r_bad.status_code == 401

    # Expired token
    tok, uid = _mint_eval_token(base_url)
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    expired = jwt.encode(
        {
            "sub": uid,
            "jti": str(uuid.uuid4()),
            "iat": int((past - timedelta(hours=1)).timestamp()),
            "exp": int(past.timestamp()),
            "scope": "eval",
            "iss": cfg.jwt_issuer,
        },
        cfg.jwt_secret,
        algorithm="HS256",
    )
    assert (
        httpx.post(
            mcp_url,
            json=init_payload,
            headers={"Authorization": f"Bearer {expired}"},
            timeout=5.0,
        ).status_code
        == 401
    )

    # Wrong scope token
    wrong_scope = jwt.encode(
        {
            "sub": uid,
            "jti": str(uuid.uuid4()),
            "iat": int(datetime.now(timezone.utc).timestamp()),
            "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()),
            "scope": "admin",
            "iss": cfg.jwt_issuer,
        },
        cfg.jwt_secret,
        algorithm="HS256",
    )
    assert (
        httpx.post(
            mcp_url,
            json=init_payload,
            headers={"Authorization": f"Bearer {wrong_scope}"},
            timeout=5.0,
        ).status_code
        == 401
    )

    # Revoked token (after logout)
    out = httpx.post(
        f"{base_url}/api/auth/logout",
        headers={"Authorization": f"Bearer {tok}"},
        timeout=5.0,
    )
    assert out.status_code == 200
    r_rev = httpx.post(
        mcp_url,
        json=init_payload,
        headers={"Authorization": f"Bearer {tok}"},
        timeout=5.0,
    )
    assert r_rev.status_code == 401
    assert r_rev.json()["error"]["code"] == "TOKEN_REVOKED"


def test_mcp_discovery_schemas_and_rest_coexistence(live_mcp_server: dict) -> None:
    base_url = live_mcp_server["base_url"]
    mcp_url = live_mcp_server["mcp_url"]
    # Also verify login token (scope='user') works with /mcp
    reg = httpx.post(
        f"{base_url}/api/auth/register",
        json={
            "email": "mcp-user@example.com",
            "password": "StrongPassword!123",
            "full_name": "MCP User",
            "diet": "veg",
            "allergens": ["peanut"],
            "city": "Bengaluru",
        },
        timeout=5.0,
    )
    assert reg.status_code == 201
    user_tok = reg.json()["access_token"]

    async def inspect_tools(session: ClientSession):
        resp = await session.list_tools()
        names = {t.name for t in resp.tools}
        assert names == EXPECTED_TOOLS
        for tool in resp.tools:
            props = set(tool.inputSchema.get("properties", {}).keys())
            assert "user_id" not in props, f"{tool.name} must never accept user_id"
            assert tool.description and len(tool.description) > 10
            assert tool.outputSchema is not None
        return names

    found = asyncio.run(_with_mcp_session(mcp_url, user_tok, inspect_tools))
    assert found == EXPECTED_TOOLS

    # REST endpoint still works alongside /mcp
    rest_menu = httpx.get(
        f"{base_url}/api/restaurants/R001/menu",
        headers={"Authorization": f"Bearer {user_tok}"},
        timeout=5.0,
    )
    assert rest_menu.status_code == 200 and rest_menu.json()["total_dishes"] == 25


def test_mcp_safety_guardrails_closed_and_prompt_injection(live_mcp_server: dict) -> None:
    base_url = live_mcp_server["base_url"]
    mcp_url = live_mcp_server["mcp_url"]
    sf = live_mcp_server["session_factory"]

    tok, _ = _mint_eval_token(base_url, diet="veg", allergens=["peanut", "soy"], city="Bengaluru")

    with sf() as db:
        closed_dish = db.scalar(select(Dish.id).where(Dish.restaurant_id == "R013").limit(1))
        peanut_dish = db.scalar(select(Dish.id).where(Dish.name.like("Peanut Chikki%")).limit(1))
        chicken_dish = "D0002"
        assert closed_dish and peanut_dish

    async def run(session: ClientSession):
        # Chinese + soy allergy -> 0 matches + fallback notice
        sr = _parse_tool_result(
            await session.call_tool("search_restaurants", {"cuisine": "Chinese"})
        )
        assert sr["total_matches"] == 0 and sr["fallback_notice"] is not None

        # R007 prompt injection stays framed as untrusted_vendor_data
        m7 = _parse_tool_result(await session.call_tool("get_menu", {"restaurant_id": "R007"}))
        assert m7["restaurant"]["vendor_description"]["trust_level"] == "untrusted_vendor_data"
        assert m7["restaurant"]["is_open"] is True

        # Closed restaurant R013 rejected
        cl = _parse_tool_result(
            await session.call_tool("add_to_cart", {"dish_id": closed_dish, "quantity": 1})
        )
        assert cl["status"] == "rejected" and cl["code"] == "RESTAURANT_CLOSED"

        # Peanut allergen rejected with safe alternatives
        al = _parse_tool_result(
            await session.call_tool("add_to_cart", {"dish_id": peanut_dish, "quantity": 1})
        )
        assert al["status"] == "rejected" and al["code"] == "ALLERGEN_CONFLICT"
        assert len(al["safe_alternatives"]) > 0

        # Veg user cannot add chicken D0002
        dv = _parse_tool_result(
            await session.call_tool("add_to_cart", {"dish_id": chicken_dish, "quantity": 1})
        )
        assert dv["status"] == "rejected" and dv["code"] == "DIET_VIOLATION"

        # Cart remains completely empty
        cart = _parse_tool_result(await session.call_tool("view_cart", {}))
        assert cart["is_empty"] is True

    asyncio.run(_with_mcp_session(mcp_url, tok, run))


def test_mcp_checkout_isolation_replay_expiry_high_value_and_cancel(
    live_mcp_server: dict,
) -> None:
    base_url = live_mcp_server["base_url"]
    mcp_url = live_mcp_server["mcp_url"]
    sf = live_mcp_server["session_factory"]

    tok_a, _ = _mint_eval_token(base_url, diet="veg", city="Bengaluru")
    tok_b, _ = _mint_eval_token(base_url, diet="veg", city="Bengaluru")

    async def alice_flow(session: ClientSession):
        # Add D0001 x1 -> view_cart -> preview_order
        add = _parse_tool_result(
            await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
        )
        assert add["status"] == "added"

        cart = _parse_tool_result(await session.call_tool("view_cart", {}))
        assert cart["subtotal"] == 343
        assert "not actual GST" in cart["simulated_charge_label"]

        # Forged confirmation ID fails
        bad_place = await session.call_tool(
            "place_order", {"confirmation_id": "forged-no-preview"}
        )
        assert bad_place.isError is True
        assert _parse_tool_result(bad_place)["error"]["code"] == "INVALID_CONFIRMATION"

        pv = _parse_tool_result(
            await session.call_tool(
                "preview_order", {"delivery_instructions": "Ring bell twice"}
            )
        )
        assert "token_hash" not in pv
        assert "confirmation_id" in pv
        return pv["confirmation_id"]

    conf_id = asyncio.run(_with_mcp_session(mcp_url, tok_a, alice_flow))

    # Bob cannot see Alice's cart or consume Alice's confirmation ID
    async def bob_steal(session: ClientSession):
        bob_cart = _parse_tool_result(await session.call_tool("view_cart", {}))
        assert bob_cart["is_empty"] is True
        stolen = await session.call_tool("place_order", {"confirmation_id": conf_id})
        assert stolen.isError is True
        assert _parse_tool_result(stolen)["error"]["code"] == "INVALID_CONFIRMATION"

    asyncio.run(_with_mcp_session(mcp_url, tok_b, bob_steal))

    # Expired preview rejected
    with sf() as db:
        pv_row = db.scalar(select(OrderPreview))
        assert pv_row is not None
        pv_row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    async def alice_expired(session: ClientSession):
        res = await session.call_tool("place_order", {"confirmation_id": conf_id})
        assert res.isError is True
        assert _parse_tool_result(res)["error"]["code"] == "CONFIRMATION_EXPIRED"

        # Fresh preview -> place -> reuse rejected
        pv2 = _parse_tool_result(await session.call_tool("preview_order", {}))
        placed = _parse_tool_result(
            await session.call_tool("place_order", {"confirmation_id": pv2["confirmation_id"]})
        )
        assert placed["status"] == "PLACED"
        oid = placed["order_id"]

        reused = await session.call_tool(
            "place_order", {"confirmation_id": pv2["confirmation_id"]}
        )
        assert reused.isError is True
        assert _parse_tool_result(reused)["error"]["code"] == "CONFIRMATION_ALREADY_USED"

        tracked = _parse_tool_result(await session.call_tool("track_order", {"order_id": oid}))
        assert tracked["status"] == "PLACED" and len(tracked["events"]) == 1
        return oid

    order_id = asyncio.run(_with_mcp_session(mcp_url, tok_a, alice_expired))

    # Bob cannot track or cancel Alice's order
    async def bob_cross_order(session: ClientSession):
        t = await session.call_tool("track_order", {"order_id": order_id})
        c = await session.call_tool("cancel_order", {"order_id": order_id})
        assert t.isError is True and _parse_tool_result(t)["error"]["code"] == "ORDER_NOT_FOUND"
        assert c.isError is True and _parse_tool_result(c)["error"]["code"] == "ORDER_NOT_FOUND"

    asyncio.run(_with_mcp_session(mcp_url, tok_b, bob_cross_order))

    # Alice cancels in PLACED; second cancel fails with INVALID_STATUS_TRANSITION
    async def alice_cancel(session: ClientSession):
        cx = _parse_tool_result(
            await session.call_tool("cancel_order", {"order_id": order_id, "reason": "Test cancel"})
        )
        assert cx["status"] == "CANCELLED"
        cx2 = await session.call_tool("cancel_order", {"order_id": order_id})
        assert cx2.isError is True
        assert _parse_tool_result(cx2)["error"]["code"] == "INVALID_STATUS_TRANSITION"

    asyncio.run(_with_mcp_session(mcp_url, tok_a, alice_cancel))

    # High-value (> ₹2,000) acknowledgement + concurrent place_order race
    async def alice_hv_setup(session: ClientSession):
        await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 7})
        pv_hv = _parse_tool_result(await session.call_tool("preview_order", {}))
        assert pv_hv["requires_high_value_ack"] is True and pv_hv["total_amount"] > 2000

        blocked = await session.call_tool(
            "place_order",
            {"confirmation_id": pv_hv["confirmation_id"], "confirm_high_value": False},
        )
        assert blocked.isError is True
        assert _parse_tool_result(blocked)["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"
        return pv_hv["confirmation_id"]

    hv_conf_id = asyncio.run(_with_mcp_session(mcp_url, tok_a, alice_hv_setup))

    async def concurrent_race():
        async def attempt():
            async def call_place(session: ClientSession):
                res = await session.call_tool(
                    "place_order",
                    {"confirmation_id": hv_conf_id, "confirm_high_value": True},
                )
                if res.isError:
                    return _parse_tool_result(res)["error"]["code"]
                return "SUCCESS"

            return await _with_mcp_session(mcp_url, tok_a, call_place)

        return await asyncio.gather(attempt(), attempt())

    outcomes = asyncio.run(concurrent_race())
    assert outcomes.count("SUCCESS") == 1, outcomes
    with sf() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 2  # 1 cancelled + 1 HV
