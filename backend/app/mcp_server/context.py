"""Request-scoped authentication and DB session context for MCP tools.

All MCP tools resolve the caller's identity strictly from these ContextVars
populated by ``McpBearerAuthMiddleware`` after verifying the Bearer JWT.
No MCP tool ever accepts a client-supplied ``user_id``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextvars import ContextVar

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.core.errors import AppError
from app.db.session import get_session_factory

_current_user_id: ContextVar[uuid.UUID | None] = ContextVar("mcp_current_user_id", default=None)
_current_scope: ContextVar[str | None] = ContextVar("mcp_current_scope", default=None)

# Test/runtime hooks (default to global app settings & session factory).
_session_factory_provider: Callable[[], sessionmaker[Session]] = get_session_factory
_settings_provider: Callable[[], Settings] = get_settings


def configure_mcp_dependencies(
    *,
    session_factory_provider: Callable[[], sessionmaker[Session]] | None = None,
    settings_provider: Callable[[], Settings] | None = None,
) -> None:
    """Optionally override DB session factory / settings providers (used by tests)."""
    global _session_factory_provider, _settings_provider
    if session_factory_provider is not None:
        _session_factory_provider = session_factory_provider
    if settings_provider is not None:
        _settings_provider = settings_provider


def reset_mcp_dependencies() -> None:
    """Restore default production DB session factory and settings providers."""
    global _session_factory_provider, _settings_provider
    _session_factory_provider = get_session_factory
    _settings_provider = get_settings


def get_mcp_session_factory() -> sessionmaker[Session]:
    """Return the active sessionmaker for MCP tool execution."""
    return _session_factory_provider()


def get_mcp_settings() -> Settings:
    """Return the active Settings instance for MCP auth and tool execution."""
    return _settings_provider()


def set_authenticated_user(user_id: uuid.UUID, scope: str):
    """Bind authenticated user identity for the current async request context."""
    tok_uid = _current_user_id.set(user_id)
    tok_scope = _current_scope.set(scope)
    return tok_uid, tok_scope


def clear_authenticated_user(tokens) -> None:
    """Reset request-scoped authentication context safely."""
    tok_uid, tok_scope = tokens
    _current_user_id.reset(tok_uid)
    _current_scope.reset(tok_scope)


def get_authenticated_user_id() -> uuid.UUID:
    """Return the verified user UUID for this MCP request, failing closed if absent."""
    uid = _current_user_id.get()
    if uid is None:
        raise AppError(
            "UNAUTHENTICATED",
            "Valid Bearer authentication is required to invoke MCP tools.",
            status_code=401,
        )
    return uid


def get_authenticated_scope() -> str | None:
    """Return the verified JWT scope ('user' or 'eval') for this MCP request."""
    return _current_scope.get()
