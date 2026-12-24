"""Automated evaluation token endpoint: POST /api/eval/token.

No custom secret header is required by default so automated challenge
evaluators can call this endpoint directly with the user profile payload.
Abuse protection is provided by:
1. EVAL_ENDPOINT_ENABLED master switch.
2. Per-IP sliding-window rate limiting (EVAL_RATE_LIMIT_PER_MINUTE).
3. Strict schema validation + isolated is_eval_user accounts with 2-hour JWTs.
4. Optional opt-in EVAL_REQUIRE_SECRET=true + EVAL_API_SECRET for locked deployments.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.errors import AppError
from app.core.rate_limit import SlidingWindowRateLimiter
from app.db.session import get_db
from app.schemas.auth import EvalTokenRequest, EvalTokenResponse
from app.services.user_service import provision_eval_user

router = APIRouter(prefix="/api/eval", tags=["eval"])

eval_rate_limiter = SlidingWindowRateLimiter(window_seconds=60.0)


@router.post("/token", response_model=EvalTokenResponse, status_code=status.HTTP_201_CREATED)
def create_eval_token(
    request: Request,
    payload: EvalTokenRequest,
    x_eval_secret: str | None = Header(default=None, alias="X-Eval-Secret"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvalTokenResponse:
    """Create a fresh isolated user with the exact supplied profile and return a 2h Bearer JWT."""
    if not settings.eval_endpoint_enabled:
        raise AppError("NOT_FOUND", "Endpoint not found.", status_code=404)

    if settings.eval_require_secret:
        expected = settings.eval_api_secret or ""
        provided = x_eval_secret or ""
        if not expected or not hmac.compare_digest(provided, expected):
            raise AppError("UNAUTHORIZED", "Invalid evaluation secret.", status_code=401)

    client_ip = request.client.host if request.client else "unknown"
    if not eval_rate_limiter.allow(client_ip, limit=settings.eval_rate_limit_per_minute):
        raise AppError(
            "RATE_LIMITED",
            "Too many evaluation token requests. Please retry shortly.",
            status_code=429,
        )

    return provision_eval_user(db, payload, settings=settings)
