"""ASGI Bearer JWT authentication middleware protecting the /mcp endpoint.

Reuses the exact same ``authenticate_token`` verification and revocation logic
used by REST endpoints. Rejects missing, malformed, expired, revoked,
inactive-user, and wrong-scope tokens with HTTP 401 before MCP dispatch.
"""

from __future__ import annotations

import json
from typing import Any

from app.core.errors import AppError
from app.mcp_server.context import (
    clear_authenticated_user,
    get_mcp_session_factory,
    get_mcp_settings,
    set_authenticated_user,
)
from app.services.user_service import authenticate_token

ALLOWED_MCP_SCOPES = frozenset({"user", "eval"})


async def _send_json_error(
    send: Any,
    *,
    status_code: int,
    code: str,
    message: str,
) -> None:
    body = json.dumps(
        {"error": {"code": code, "message": message, "details": {}}}
    ).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"www-authenticate", b"Bearer"),
    ]
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def _extract_bearer(headers: list[tuple[bytes, bytes]]) -> str | None:
    auth_values = [v for k, v in headers if k.lower() == b"authorization"]
    if not auth_values:
        return None
    raw = auth_values[0].decode("latin-1").strip()
    parts = raw.split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        return None
    return parts[1]


class McpBearerAuthMiddleware:
    """Wrap the MCP Streamable HTTP ASGI app with strict Bearer JWT authentication."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        token = _extract_bearer(scope.get("headers", []))
        if not token:
            await _send_json_error(
                send,
                status_code=401,
                code="MISSING_TOKEN",
                message="Authorization: Bearer <JWT> header is required for /mcp.",
            )
            return

        settings = get_mcp_settings()
        session_factory = get_mcp_session_factory()
        try:
            with session_factory() as db:
                user, claims = authenticate_token(db, token, settings=settings)
                if claims.scope not in ALLOWED_MCP_SCOPES:
                    await _send_json_error(
                        send,
                        status_code=401,
                        code="INVALID_SCOPE",
                        message="Token scope is not permitted for /mcp.",
                    )
                    return
                user_id = user.id
                token_scope = claims.scope
        except AppError as exc:
            await _send_json_error(
                send,
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
            )
            return

        ctx_tokens = set_authenticated_user(user_id, token_scope)
        try:
            await self._app(scope, receive, send)
        finally:
            clear_authenticated_user(ctx_tokens)
