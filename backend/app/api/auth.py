"""Authentication endpoints: register, login, and logout."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context
from app.db.session import get_db
from app.schemas.auth import LoginRequest, LogoutResponse, RegisterRequest, TokenResponse
from app.services.user_service import login_user, register_user, revoke_token

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)) -> TokenResponse:
    """Register a new web user and issue a 24-hour Bearer JWT."""
    return register_user(db, payload)


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    """Authenticate an existing user and issue a 24-hour Bearer JWT."""
    return login_user(db, payload)


@router.post("/logout", response_model=LogoutResponse)
def logout(
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> LogoutResponse:
    """Revoke the caller's current JWT so it cannot be reused."""
    revoke_token(db, ctx.claims)
    return LogoutResponse()
