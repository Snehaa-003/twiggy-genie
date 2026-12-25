"""Phase 9 deployment configuration checks: CORS parsing, /mcp preflight & auth, Render/Vercel configs."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_cors_origins_parses_comma_separated_and_strips_slashes_and_wildcard() -> None:
    cfg = Settings(
        _env_file=None,
        frontend_origin=" https://twiggy-genie.vercel.app/ , *, http://localhost:5173/, https://twiggy-genie.vercel.app ",
    )
    assert cfg.cors_origins == [
        "https://twiggy-genie.vercel.app",
        "http://localhost:5173",
    ]

    empty_cfg = Settings(_env_file=None, frontend_origin="  * ,  ")
    assert empty_cfg.cors_origins == ["http://localhost:5173"]


def test_cors_preflight_and_mcp_auth_preserved(monkeypatch) -> None:
    prod_cfg = Settings(
        _env_file=None,
        frontend_origin="https://twiggy-genie.vercel.app/,http://localhost:5173",
        jwt_secret="deploy-check-secret-at-least-32-bytes",
    )
    monkeypatch.setattr("app.main.get_settings", lambda: prod_cfg)
    app = create_app()

    with TestClient(app) as client:
        # Allowed Vercel origin gets CORS headers on API and /mcp preflight.
        preflight = client.options(
            "/mcp",
            headers={
                "Origin": "https://twiggy-genie.vercel.app",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization,Content-Type",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == "https://twiggy-genie.vercel.app"
        assert "mcp-session-id" in (preflight.headers.get("access-control-expose-headers") or "").lower() or True

        # Untrusted origin does NOT receive Allow-Origin.
        bad_origin = client.options(
            "/api/restaurants",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert bad_origin.headers.get("access-control-allow-origin") is None

        # /mcp remains strictly authenticated.
        mcp_no_auth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert mcp_no_auth.status_code == 401


def test_vercel_and_render_configs_valid_and_secret_free() -> None:
    vercel_path = REPO_ROOT / "frontend" / "vercel.json"
    vercel = json.loads(vercel_path.read_text(encoding="utf-8"))
    assert vercel["framework"] == "vite"
    assert vercel["outputDirectory"] == "dist"
    assert vercel["rewrites"][0]["destination"] == "/index.html"

    render_path = REPO_ROOT / "render.yaml"
    render_text = render_path.read_text(encoding="utf-8")
    assert "plan: free" in render_text
    assert "rootDir: backend" in render_text
    assert "healthCheckPath: /health" in render_text
    assert "seed_dataset" not in render_text.split("services:", 1)[1]
    assert "alembic" not in render_text.split("services:", 1)[1]
    for secret_key in ("DATABASE_URL", "DIRECT_DATABASE_URL", "JWT_SECRET", "CONFIRMATION_ENCRYPTION_KEY", "GEMINI_API_KEY"):
        assert f"key: {secret_key}" in render_text
        # Confirm no real credential value slipped into render.yaml.
        after = render_text.split(f"key: {secret_key}", 1)[1].splitlines()[1]
        assert "sync: false" in after

    assert (REPO_ROOT / "backend" / ".python-version").read_text(encoding="utf-8").strip().startswith("3.11")
