"""Pydantic schemas for multi-turn Genie chat, conversations, and SSE metadata."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class ChatRequest(BaseModel):
    """Request body for POST /api/chat and POST /api/chat/stream."""

    message: str = Field(min_length=1, max_length=1000)
    conversation_id: uuid.UUID | None = None

    @field_validator("message")
    @classmethod
    def _clean_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message cannot be blank.")
        return cleaned


class ToolTraceItem(BaseModel):
    """Redacted summary of one tool invocation performed during a turn."""

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: Literal["ok", "error", "blocked"]
    summary: dict[str, Any] = Field(default_factory=dict)
    latency_ms: int = 0


class PendingCheckoutView(BaseModel):
    """Safe client-facing pending checkout summary (NEVER exposes confirmation IDs)."""

    stage: Literal["awaiting_normal_confirmation", "awaiting_high_value_ack"]
    total_amount: int
    requires_high_value_ack: bool
    normal_confirmed: bool
    high_value_acknowledged: bool
    expires_at: datetime
    preview_summary: dict[str, Any]


class ChatMetrics(BaseModel):
    """Safe operational metrics (never contains keys, tokens, or PII)."""

    model: str
    latency_ms: int
    tool_call_count: int
    error_category: str | None = None


class ChatResponse(BaseModel):
    """Non-streaming response returned by POST /api/chat."""

    conversation_id: uuid.UUID
    message_id: uuid.UUID
    reply: str
    tool_traces: list[ToolTraceItem] = Field(default_factory=list)
    pending_checkout: PendingCheckoutView | None = None
    order_placed: dict[str, Any] | None = None
    needs_clarification: bool = False
    metrics: ChatMetrics


class MessageView(BaseModel):
    """Persisted message record (all sensitive tokens redacted)."""

    id: uuid.UUID
    role: Literal["user", "assistant", "tool"]
    content: str
    tool_calls_json: list[dict[str, Any]] | None = None
    tool_name: str | None = None
    tool_result_json: dict[str, Any] | None = None
    created_at: datetime


class ConversationSummary(BaseModel):
    """Compact conversation row for GET /api/chat/conversations."""

    id: uuid.UUID
    title: str
    message_count: int
    has_pending_checkout: bool
    created_at: datetime
    updated_at: datetime


class ConversationListResponse(BaseModel):
    """Paginated list of conversations belonging to the authenticated user."""

    conversations: list[ConversationSummary]
    total: int
    limit: int
    offset: int


class ConversationDetailResponse(BaseModel):
    """Full conversation history and safe pending checkout state."""

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime
    pending_checkout: PendingCheckoutView | None = None
    messages: list[MessageView]
