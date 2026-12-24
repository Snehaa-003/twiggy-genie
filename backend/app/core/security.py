"""Argon2id password hashing and HS256 JWT signing/verification."""

from __future__ import annotations

import base64
import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings, get_settings
from app.core.errors import AppError

TokenScope = Literal["user", "eval"]

_password_hasher = PasswordHasher()


@dataclass(frozen=True)
class TokenPayload:
    """Verified JWT claims extracted from a Bearer access token."""

    sub: uuid.UUID
    jti: uuid.UUID
    scope: TokenScope
    exp: datetime


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(password_hash: str, plain_password: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def create_access_token(
    user_id: uuid.UUID,
    *,
    scope: TokenScope = "user",
    settings: Settings | None = None,
) -> tuple[str, uuid.UUID, int]:
    """Create a signed HS256 JWT.

    Returns ``(token, jti, expires_in_seconds)``.
    Web sessions expire in 24 hours; eval tokens expire in 2 hours.
    """
    cfg = settings or get_settings()
    expire_hours = (
        cfg.jwt_eval_expire_hours if scope == "eval" else cfg.jwt_web_expire_hours
    )
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(hours=expire_hours)
    jti = uuid.uuid4()

    claims = {
        "sub": str(user_id),
        "jti": str(jti),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
        "scope": scope,
        "iss": cfg.jwt_issuer,
    }
    token = jwt.encode(claims, cfg.jwt_secret, algorithm="HS256")
    return token, jti, expire_hours * 3600


def decode_access_token(token: str, *, settings: Settings | None = None) -> TokenPayload:
    """Verify signature, algorithm (HS256 only), issuer, and expiry of a JWT."""
    cfg = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            cfg.jwt_secret,
            algorithms=["HS256"],
            issuer=cfg.jwt_issuer,
            options={"require": ["sub", "jti", "iat", "exp", "scope", "iss"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            "TOKEN_EXPIRED",
            "Authentication token has expired.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise AppError(
            "INVALID_TOKEN",
            "Authentication token is invalid.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    scope = payload.get("scope")
    if scope not in ("user", "eval"):
        raise AppError(
            "INVALID_TOKEN",
            "Authentication token scope is invalid.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        user_id = uuid.UUID(str(payload["sub"]))
        jti = uuid.UUID(str(payload["jti"]))
    except (ValueError, TypeError) as exc:
        raise AppError(
            "INVALID_TOKEN",
            "Authentication token identifiers are invalid.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    exp = datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc)
    return TokenPayload(sub=user_id, jti=jti, scope=scope, exp=exp)


_SENSITIVE_KEYS = frozenset(
    {
        "confirmation_id",
        "encrypted_confirmation_id",
        "token_hash",
        "access_token",
        "password",
        "password_hash",
        "authorization",
        "api_key",
        "gemini_api_key",
        "jwt_secret",
    }
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_.]+", re.I)


def _get_fernet(settings: Settings | None = None) -> Fernet:
    cfg = settings or get_settings()
    raw_key = (cfg.confirmation_encryption_key or "").strip()
    if raw_key and raw_key != "replace-with-fernet-key":
        return Fernet(raw_key.encode("utf-8"))
    # Safe domain-separated fallback for local/test runs where a dedicated key is unset.
    derived = hashlib.sha256(f"{cfg.jwt_secret}:twiggy-genie-confirmation-enc".encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_confirmation_token(raw_token: str, *, settings: Settings | None = None) -> str:
    """Encrypt a pending checkout confirmation ID using Fernet (AES-128-CBC + HMAC-SHA256)."""
    return _get_fernet(settings).encrypt(raw_token.encode("utf-8")).decode("utf-8")


def decrypt_confirmation_token(ciphertext: str, *, settings: Settings | None = None) -> str:
    """Decrypt a stored confirmation ciphertext; raises AppError if tampered or key changed."""
    try:
        return _get_fernet(settings).decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise AppError(
            "PENDING_CHECKOUT_INVALID",
            "Stored checkout confirmation could not be verified. Please request a fresh preview.",
            status_code=409,
        ) from exc


def redact_sensitive(value: Any, *, extra_secrets: tuple[str, ...] = ()) -> Any:
    """Recursively redact secrets, tokens, and confirmation IDs from logs, messages, and SSE."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            if str(k).strip().lower() in _SENSITIVE_KEYS:
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = redact_sensitive(v, extra_secrets=extra_secrets)
        return sanitized
    if isinstance(value, list):
        return [redact_sensitive(item, extra_secrets=extra_secrets) for item in value]
    if isinstance(value, str):
        text = _BEARER_RE.sub(r"\1[REDACTED]", value)
        for secret in extra_secrets:
            if secret and len(secret) >= 8:
                text = text.replace(secret, "[REDACTED]")
        return text
    return value
