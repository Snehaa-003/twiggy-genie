"""Encrypted multi-turn pending checkout state and strict confirmation classifiers."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.security import (
    decrypt_confirmation_token,
    encrypt_confirmation_token,
    redact_sensitive,
)
from app.db.models import Cart, OrderPreview, PendingCheckout, User
from app.schemas.chat import PendingCheckoutView


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def compute_profile_fingerprint(user: User) -> str:
    """Hash safety-relevant profile fields so edits invalidate any pending checkout."""
    allergens = sorted({a.strip().lower() for a in (user.allergens or []) if a and a.strip()})
    raw = f"{(user.diet or '').strip().lower()}|{','.join(allergens)}|{user.budget}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# Strictly unambiguous confirmation patterns (English + Hinglish + Devanagari Hindi).
_EXPLICIT_NORMAL_CONFIRM_RE = re.compile(
    r"("
    r"\b(?:yes,?\s+(?:please\s+)?(?:place|confirm|submit)\s+(?:my\s+|the\s+)?order|"
    r"(?:please\s+)?(?:place|confirm|submit)\s+(?:my\s+|the\s+)?order(?:\s+now)?|"
    r"yes,?\s+place\s+it|"
    r"go\s+ahead\s+and\s+place\s+(?:my\s+|the\s+)?order|"
    r"confirmed?,?\s+place\s+(?:my\s+|the\s+)?order|"
    r"haan,?\s+(?:mera\s+)?order\s+(?:place|confirm)\s+kar(?:o|do))\b|"
    r"हाँ,?\s*(?:मेरा\s+)?ऑर्डर\s*(?:प्लेस|कन्फर्म)\s*(?:करो|कर\s*दो|कीजिए)|"
    r"(?:मेरा\s+)?ऑर्डर\s*(?:प्लेस|कन्फर्म)\s*(?:करो|कर\s*दो|कीजिए)"
    r")",
    re.I,
)

# Phrases that must NEVER be accepted as explicit confirmation on their own.
_NEGATIVE_CONFIRM_RE = re.compile(
    r"(\b(?:don'?t|do\s+not|cancel|stop|wait|hold\s+on|nahi|not\s+yet|change)\b|नहीं|मत|रुक|कैंसल)",
    re.I,
)

# Strictly explicit acknowledgement for > ₹2,000 or over-budget orders.
_EXPLICIT_HIGH_VALUE_ACK_RE = re.compile(
    r"("
    r"\b(?:(?:i\s+)?acknowledge\s+(?:the\s+)?(?:high[\s-]?value|total|amount|budget|cost)|"
    r"(?:yes,?\s+)?(?:i\s+)?confirm\s+(?:the\s+)?(?:high[\s-]?value|over[\s-]?budget|above[\s-]?budget|extra\s+cost|₹?\s*\d{3,6})|"
    r"confirm\s+high[\s-]?value|"
    r"(?:yes,?\s+)?proceed\s+(?:even\s+though|despite|above\s+budget|over\s+budget|with\s+(?:the\s+)?high[\s-]?value)|"
    r"(?:yes,?\s+)?i\s+understand\s+it\s+exceeds\s+(?:my\s+budget|2000|₹\s*2,?000)|"
    r"haan,?\s+(?:high[\s-]?value|jyada\s+amount|zyada\s+amount|budget\s+se\s+upar)\s+(?:confirm|manzoor)\s+hai)\b|"
    r"हाँ,?\s*(?:ज़्यादा|ज्यादा|अधिक)\s*(?:राशि|अमाउंट|बजट)\s*(?:मंज़ूर|मंजूर|स्वीकार)\s*है"
    r")",
    re.I,
)

_CHECKOUT_INTENT_RE = re.compile(
    r"\b(checkout|check\s+out|preview(\s+my)?\s+order|ready\s+to\s+order|review\s+(my\s+)?cart|bill\s+please)\b",
    re.I,
)


def is_explicit_order_confirmation(text: str) -> bool:
    """Return True ONLY for unambiguous order-placement confirmation messages."""
    cleaned = text.strip()
    if not cleaned or _NEGATIVE_CONFIRM_RE.search(cleaned):
        return False
    return bool(_EXPLICIT_NORMAL_CONFIRM_RE.search(cleaned))


def is_explicit_high_value_ack(text: str) -> bool:
    """Return True ONLY for a separate explicit high-value / over-budget acknowledgement."""
    cleaned = text.strip()
    if not cleaned or _NEGATIVE_CONFIRM_RE.search(cleaned):
        return False
    return bool(_EXPLICIT_HIGH_VALUE_ACK_RE.search(cleaned))


def is_checkout_intent(text: str) -> bool:
    """Return True when the user asks to preview/check out their cart."""
    return bool(_CHECKOUT_INTENT_RE.search(text.strip()))


def to_pending_checkout_view(row: PendingCheckout | None) -> PendingCheckoutView | None:
    """Convert ORM PendingCheckout to a safe client-facing summary (no token)."""
    if row is None:
        return None
    stage = (
        "awaiting_high_value_ack"
        if (row.requires_high_value_ack and row.normal_confirmed)
        else "awaiting_normal_confirmation"
    )
    return PendingCheckoutView(
        stage=stage,
        total_amount=row.total_amount,
        requires_high_value_ack=row.requires_high_value_ack,
        normal_confirmed=row.normal_confirmed,
        high_value_acknowledged=row.high_value_acknowledged,
        expires_at=_ensure_utc(row.expires_at),
        preview_summary=redact_sensitive(dict(row.preview_summary_json or {})),
    )


def get_valid_pending_checkout(
    session: Session,
    conversation_id: uuid.UUID,
    user: User,
    *,
    now_utc: datetime | None = None,
) -> tuple[PendingCheckout | None, str | None]:
    """Return ``(pending_row, invalidation_reason)``.

    Automatically removes stale rows when expired, already consumed, cart changed,
    or user diet/allergens/budget changed.
    """
    now = _ensure_utc(now_utc or datetime.now(timezone.utc))
    row = session.get(PendingCheckout, conversation_id)
    if row is None or row.user_id != user.id:
        return None, None

    if _ensure_utc(row.expires_at) <= now:
        session.delete(row)
        session.commit()
        return None, "expired"

    preview = session.get(OrderPreview, row.preview_id)
    if preview is None or preview.used_at is not None:
        session.delete(row)
        session.commit()
        return None, "consumed"

    cart = session.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is None or not cart.restaurant_id or cart.version != row.cart_version:
        session.delete(row)
        session.commit()
        return None, "cart_changed"

    if row.profile_fingerprint != compute_profile_fingerprint(user):
        session.delete(row)
        session.commit()
        return None, "profile_changed"

    return row, None


def save_pending_checkout(
    session: Session,
    conversation_id: uuid.UUID,
    user: User,
    preview_result: dict[str, Any],
    *,
    settings: Settings | None = None,
) -> PendingCheckout:
    """Encrypt ``confirmation_id`` with Fernet and persist pending checkout state."""
    raw_token = str(preview_result["confirmation_id"])
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    preview_row = session.scalar(
        select(OrderPreview).where(
            OrderPreview.token_hash == token_hash,
            OrderPreview.user_id == user.id,
        )
    )
    if preview_row is None:
        raise ValueError("OrderPreview row not found for issued confirmation token.")

    cart = session.scalar(select(Cart).where(Cart.user_id == user.id))
    cart_version = cart.version if cart else preview_row.cart_version

    # Build safe display summary strictly excluding raw confirmation_id.
    safe_summary = {
        k: v
        for k, v in preview_result.items()
        if k != "confirmation_id"
    }
    safe_summary = redact_sensitive(safe_summary, extra_secrets=(raw_token,))

    ciphertext = encrypt_confirmation_token(raw_token, settings=settings)
    expires_at = _ensure_utc(preview_row.expires_at)
    profile_fp = compute_profile_fingerprint(user)

    existing = session.get(PendingCheckout, conversation_id)
    if existing is not None:
        existing.user_id = user.id
        existing.preview_id = preview_row.id
        existing.encrypted_confirmation_id = ciphertext
        existing.cart_version = cart_version
        existing.profile_fingerprint = profile_fp
        existing.total_amount = int(preview_result["total_amount"])
        existing.requires_high_value_ack = bool(preview_result.get("requires_high_value_ack", False))
        existing.normal_confirmed = False
        existing.high_value_acknowledged = False
        existing.preview_summary_json = safe_summary
        existing.expires_at = expires_at
        row = existing
    else:
        row = PendingCheckout(
            conversation_id=conversation_id,
            user_id=user.id,
            preview_id=preview_row.id,
            encrypted_confirmation_id=ciphertext,
            cart_version=cart_version,
            profile_fingerprint=profile_fp,
            total_amount=int(preview_result["total_amount"]),
            requires_high_value_ack=bool(preview_result.get("requires_high_value_ack", False)),
            normal_confirmed=False,
            high_value_acknowledged=False,
            preview_summary_json=safe_summary,
            expires_at=expires_at,
        )
        session.add(row)

    session.commit()
    session.refresh(row)
    return row


def decrypt_pending_token(row: PendingCheckout, *, settings: Settings | None = None) -> str:
    """Decrypt pending checkout confirmation ID strictly in memory for place_order."""
    return decrypt_confirmation_token(row.encrypted_confirmation_id, settings=settings)


def clear_pending_checkout(session: Session, conversation_id: uuid.UUID) -> None:
    """Remove pending checkout state after successful order placement or cancellation."""
    row = session.get(PendingCheckout, conversation_id)
    if row is not None:
        session.delete(row)
        session.commit()
