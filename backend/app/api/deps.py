"""Shared FastAPI dependencies for DB sessions and Bearer JWT authentication."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import TokenPayload
from app.db.models import User
from app.db.session import get_db
from app.services.user_service import authenticate_token


@dataclass(frozen=True)
class AuthContext:
    """Authenticated user paired with verified JWT claims."""

    user: User
    claims: TokenPayload


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise AppError(
            "MISSING_TOKEN",
            "Authorization Bearer token is required.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AppError(
            "INVALID_TOKEN",
            "Authorization header must be in the format 'Bearer <token>'.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1]


def get_auth_context(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Validate Bearer JWT, revocation table, and active user record."""
    token = _extract_bearer_token(authorization)
    user, claims = authenticate_token(db, token)
    return AuthContext(user=user, claims=claims)


def get_current_user(ctx: AuthContext = Depends(get_auth_context)) -> User:
    """Return the authenticated User ORM object."""
    return ctx.user
