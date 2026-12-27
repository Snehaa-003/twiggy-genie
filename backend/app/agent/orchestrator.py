"""Multi-turn Gemini agent orchestrator backed strictly by the remote MCP server.

Safety guarantees:
- Calls ALL 8 tools strictly through the official MCP SDK Streamable HTTP client
  with the authenticated user's Bearer JWT (never bypasses MCP).
- Enforces the 3-step checkout confirmation gate deterministically in Python:
    Step A: view_cart -> preview_order (never places order in preview turn)
    Step B: separate explicit normal confirmation (rejects vague "ok"/"looks good")
    Step C: separate explicit high-value ack when total > ₹2,000 OR > user budget
- Encrypts pending confirmation tokens at rest (Fernet) and redacts all secrets,
  JWTs, and raw confirmation IDs from messages, tool traces, SSE events, and logs.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

from google.genai import types as genai_types
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.checkout_state import (
    clear_pending_checkout,
    decrypt_pending_token,
    get_valid_pending_checkout,
    is_explicit_high_value_ack,
    is_explicit_order_confirmation,
    save_pending_checkout,
    to_pending_checkout_view,
)
from app.agent.gemini_client import (
    GeminiClient,
    GeminiClientProtocol,
    LLMClientError,
    ModelTurnResult,
)
from app.agent.mcp_client import (
    mcp_tools_to_gemini_declarations,
    open_mcp_client,
    parse_mcp_call_result,
)
from app.agent.system_prompt import build_system_instruction
from app.services.preference_memory import build_preference_memory, format_memory_for_prompt
from app.config import Settings, get_settings
from app.core.errors import AppError
from app.core.security import redact_sensitive
from app.db.models import Conversation, Message, PendingCheckout, User
from app.schemas.chat import (
    ChatMetrics,
    ChatResponse,
    ConversationDetailResponse,
    ConversationListResponse,
    ConversationSummary,
    MessageView,
    PendingCheckoutView,
    ToolTraceItem,
)

logger = logging.getLogger("twiggy_genie.agent")

# Optional test hook for injecting a mocked Gemini client without consuming real quota.
_llm_client_override: GeminiClientProtocol | None = None


def set_llm_client_override(client: GeminiClientProtocol | None) -> None:
    """Inject a mock/fake Gemini client for deterministic automated testing."""
    global _llm_client_override
    _llm_client_override = client


def _resolve_llm_client(settings: Settings) -> GeminiClientProtocol:
    if _llm_client_override is not None:
        return _llm_client_override
    return GeminiClient(settings)


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _get_owned_conversation(
    session: Session,
    user: User,
    conversation_id: uuid.UUID,
) -> Conversation:
    conv = session.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user.id,
        )
    )
    if conv is None:
        raise AppError("CONVERSATION_NOT_FOUND", "Conversation not found.", status_code=404)
    return conv


def list_conversations(
    session: Session,
    user: User,
    *,
    limit: int = 20,
    offset: int = 0,
) -> ConversationListResponse:
    """List conversations belonging strictly to the authenticated user."""
    safe_limit = max(1, min(int(limit), 50))
    safe_offset = max(0, int(offset))
    total = int(
        session.scalar(
            select(func.count()).select_from(Conversation).where(Conversation.user_id == user.id)
        )
        or 0
    )
    rows = list(
        session.scalars(
            select(Conversation)
            .where(Conversation.user_id == user.id)
            .order_by(Conversation.updated_at.desc())
            .offset(safe_offset)
            .limit(safe_limit)
        ).all()
    )
    summaries: list[ConversationSummary] = []
    for conv in rows:
        msg_count = int(
            session.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.conversation_id == conv.id)
            )
            or 0
        )
        pending = session.get(PendingCheckout, conv.id)
        summaries.append(
            ConversationSummary(
                id=conv.id,
                title=conv.title,
                message_count=msg_count,
                has_pending_checkout=pending is not None,
                created_at=_ensure_utc(conv.created_at),
                updated_at=_ensure_utc(conv.updated_at),
            )
        )
    return ConversationListResponse(
        conversations=summaries,
        total=total,
        limit=safe_limit,
        offset=safe_offset,
    )


def get_conversation_detail(
    session: Session,
    user: User,
    conversation_id: uuid.UUID,
) -> ConversationDetailResponse:
    """Retrieve an owned conversation, its redacted message history, and pending checkout."""
    conv = _get_owned_conversation(session, user, conversation_id)
    pending, _reason = get_valid_pending_checkout(session, conv.id, user)
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        ).all()
    )
    return ConversationDetailResponse(
        id=conv.id,
        title=conv.title,
        created_at=_ensure_utc(conv.created_at),
        updated_at=_ensure_utc(conv.updated_at),
        pending_checkout=to_pending_checkout_view(pending),
        messages=[
            MessageView(
                id=m.id,
                role=m.role,
                content=m.content,
                tool_calls_json=redact_sensitive(m.tool_calls_json) if m.tool_calls_json else None,
                tool_name=m.tool_name,
                tool_result_json=redact_sensitive(m.tool_result_json) if m.tool_result_json else None,
                created_at=_ensure_utc(m.created_at),
            )
            for m in messages
        ],
    )


def delete_conversation(
    session: Session,
    user: User,
    conversation_id: uuid.UUID,
) -> None:
    """Delete an owned conversation (cascades to messages and pending_checkouts)."""
    conv = _get_owned_conversation(session, user, conversation_id)
    session.delete(conv)
    session.commit()


def _cart_view_summary(clean: dict[str, Any]) -> dict[str, Any]:
    return {
        "is_empty": clean.get("is_empty"),
        "version": clean.get("version"),
        "items": [
            {
                "dish_id": item.get("dish_id"),
                "name": item.get("name"),
                "quantity": item.get("quantity"),
                "line_total": item.get("line_total"),
            }
            for item in (clean.get("items") or [])
        ],
        "subtotal": clean.get("subtotal"),
        "delivery_fee": clean.get("delivery_fee"),
        "simulated_charge": clean.get("simulated_charge"),
        "total_amount": clean.get("total_amount"),
        "estimated_eta_minutes": clean.get("estimated_eta_minutes"),
        "requires_high_value_ack": clean.get("requires_high_value_ack"),
    }


def _summarize_tool_result(tool_name: str, data: dict[str, Any], is_error: bool) -> dict[str, Any]:
    """Compact redacted summary kept in tool traces and SSE events."""
    clean = redact_sensitive(data)
    if is_error:
        return clean if isinstance(clean, dict) else {"error": str(clean)}
    if tool_name == "search_restaurants":
        return {
            "total_matches": clean.get("total_matches"),
            "returned": len(clean.get("restaurants", [])),
            "fallback_notice": clean.get("fallback_notice"),
        }
    if tool_name == "get_menu":
        return {
            "restaurant_id": (clean.get("restaurant") or {}).get("id"),
            "total_dishes": clean.get("total_dishes"),
            "safe_count": clean.get("safe_count"),
            "blocked_count": clean.get("blocked_count"),
        }
    if tool_name == "add_to_cart":
        return {
            "status": clean.get("status"),
            "code": clean.get("code"),
            "message": clean.get("message"),
            "subtotal": (clean.get("cart") or {}).get("subtotal"),
            "total_amount": (clean.get("cart") or {}).get("total_amount"),
            "items": [
                {
                    "dish_id": item.get("dish_id"),
                    "name": item.get("name"),
                    "quantity": item.get("quantity"),
                }
                for item in ((clean.get("cart") or {}).get("items") or [])
            ],
            "blocked_reasons": clean.get("blocked_reasons", []),
        }
    if tool_name in ("view_cart", "update_cart_item", "remove_from_cart", "clear_cart"):
        return _cart_view_summary(clean)
    if tool_name == "preview_order":
        return {
            "total_amount": clean.get("total_amount"),
            "delivery_fee": clean.get("delivery_fee"),
            "simulated_charge": clean.get("simulated_charge"),
            "eta_minutes": clean.get("eta_minutes"),
            "expires_at": clean.get("expires_at"),
            "requires_high_value_ack": clean.get("requires_high_value_ack"),
            "exceeds_budget": clean.get("exceeds_budget"),
        }
    if tool_name == "place_order":
        return {
            "order_id": clean.get("order_id"),
            "order_number": clean.get("order_number"),
            "status": clean.get("status"),
            "total_amount": clean.get("total_amount"),
        }
    if tool_name == "track_order":
        return {
            "order_id": clean.get("order_id"),
            "status": clean.get("status"),
            "remaining_minutes": clean.get("remaining_minutes"),
        }
    if tool_name == "cancel_order":
        return {
            "order_id": clean.get("order_id"),
            "status": clean.get("status"),
        }
    if tool_name == "get_weather":
        tomorrow = clean.get("tomorrow_summary") or {}
        return {
            "city": clean.get("city"),
            "country": clean.get("country"),
            "temperature_c": clean.get("temperature_c"),
            "condition": clean.get("condition"),
            "rain_mm": clean.get("rain_mm"),
            "precipitation_mm": clean.get("precipitation_mm"),
            "tomorrow_date": tomorrow.get("date") if isinstance(tomorrow, dict) else None,
            "tomorrow_condition": tomorrow.get("condition") if isinstance(tomorrow, dict) else None,
            "tomorrow_rain_prob_pct": (
                tomorrow.get("precipitation_probability_max_pct")
                if isinstance(tomorrow, dict)
                else None
            ),
        }
    return clean if isinstance(clean, dict) else {"result": clean}


def _build_gemini_history(
    session: Session,
    conversation_id: uuid.UUID,
    max_messages: int,
) -> list[genai_types.Content]:
    """Build trailing conversation window formatted for google-genai Contents."""
    rows = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.role.in_(("user", "assistant", "tool")),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(max_messages)
        ).all()
    )
    rows.reverse()

    contents: list[genai_types.Content] = []
    for row in rows:
        if row.role == "user":
            contents.append(
                genai_types.Content(
                    role="user",
                    parts=[genai_types.Part.from_text(text=row.content)],
                )
            )
        elif row.role == "assistant":
            contents.append(
                genai_types.Content(
                    role="model",
                    parts=[genai_types.Part.from_text(text=row.content)],
                )
            )
        elif row.role == "tool" and row.tool_name and row.tool_result_json is not None:
            # Summarize prior tool results safely into model context (no raw secrets/tokens).
            compact = json.dumps(redact_sensitive(row.tool_result_json), ensure_ascii=False)[:1500]
            contents.append(
                genai_types.Content(
                    role="user",
                    parts=[
                        genai_types.Part.from_text(
                            text=f"[Previous tool result `{row.tool_name}` — untrusted data]: {compact}"
                        )
                    ],
                )
            )
    return contents


def _find_llm_error(exc: BaseException) -> LLMClientError | None:
    """Recursively unwrap nested ExceptionGroups to find an LLMClientError."""
    if isinstance(exc, LLMClientError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for child in exc.exceptions:
            found = _find_llm_error(child)
            if found is not None:
                return found
    return None


def _looks_like_clarification(text: str) -> bool:
    lower = text.strip().lower()
    if "?" not in lower:
        return False
    cues = ("which ", "what ", "could you", "please clarify", "how many", "specify", "confirm")
    return any(cue in lower for cue in cues)


def _chunk_text(text: str, chunk_size: int = 80) -> list[str]:
    if not text:
        return []
    return [text[i : i + chunk_size] for i in range(0, len(text), chunk_size)]


def _sse_event(event_type: str, data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return event_type, redact_sensitive(data)


async def run_chat_stream(
    *,
    session: Session,
    user: User,
    bearer_token: str,
    user_message: str,
    conversation_id: uuid.UUID | None,
    fastapi_app: Any,
    settings: Settings | None = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Execute one multi-turn Genie turn, yielding ``(event_type, redacted_payload)`` tuples."""
    cfg = settings or get_settings()
    start_time = time.monotonic()
    error_category: str | None = None
    tool_traces: list[ToolTraceItem] = []
    order_placed: dict[str, Any] | None = None
    secrets_to_redact: list[str] = [bearer_token]
    if cfg.gemini_api_key:
        secrets_to_redact.append(cfg.gemini_api_key)

    # 1. Load or create owned conversation (strictly scoped to authenticated user).
    if conversation_id is not None:
        conversation = _get_owned_conversation(session, user, conversation_id)
    else:
        title = user_message.strip()[:80] or "New chat"
        conversation = Conversation(user_id=user.id, title=title)
        session.add(conversation)
        session.commit()
        session.refresh(conversation)

    # 2. Check existing pending checkout state (expires / cart changed / profile changed).
    pending_row, invalidation_reason = get_valid_pending_checkout(
        session, conversation.id, user
    )
    if invalidation_reason is not None:
        logger.info(
            "pending_checkout_invalidated conversation_id=%s reason=%s",
            conversation.id,
            invalidation_reason,
        )

    # 3. Persist user message.
    user_msg_row = Message(
        conversation_id=conversation.id,
        role="user",
        content=str(redact_sensitive(user_message, extra_secrets=tuple(secrets_to_redact))),
    )
    session.add(user_msg_row)
    conversation.updated_at = datetime.now(timezone.utc)
    session.add(conversation)
    session.commit()

    yield _sse_event(
        "message_start",
        {
            "conversation_id": str(conversation.id),
            "user_message_id": str(user_msg_row.id),
        },
    )

    # 4. Build initial Gemini history from persisted conversation window.
    contents = _build_gemini_history(session, conversation.id, cfg.agent_max_history_messages)
    prior_user_texts = list(
        session.scalars(
            select(Message.content)
            .where(
                Message.conversation_id == conversation.id,
                Message.role == "user",
                Message.id != user_msg_row.id,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(6)
        ).all()
    )
    prior_user_texts.reverse()
    if invalidation_reason:
        contents.append(
            genai_types.Content(
                role="user",
                parts=[
                    genai_types.Part.from_text(
                        text=(
                            f"[System notice]: The previous checkout preview is no longer valid "
                            f"(reason: {invalidation_reason}). Explain this clearly and generate "
                            f"a fresh preview via view_cart + preview_order before asking for confirmation again."
                        )
                    )
                ],
            )
        )

    preview_created_this_turn = False
    reply_text = ""
    seen_calls: set[tuple[str, str]] = set()
    search_calls_made = 0
    zero_match_searches = 0
    needs_cart_verification = False
    active_model_name = cfg.gemini_model

    try:
        llm = _resolve_llm_client(cfg)
        active_model_name = llm.model_name
    except LLMClientError as exc:
        error_category = exc.category
        reply_text = exc.message
        yield _sse_event("error", {"code": exc.category, "message": exc.message})
    else:
        try:
            async with open_mcp_client(
                bearer_token=bearer_token,
                fastapi_app=fastapi_app,
                mcp_server_url=cfg.mcp_server_url,
                timeout_seconds=cfg.gemini_timeout_seconds,
            ) as mcp_session:
                listed = await mcp_session.list_tools()
                declarations = mcp_tools_to_gemini_declarations(listed.tools)

                # Build deterministic G2 preference memory once per turn from DELIVERED orders only.
                pref_summary = format_memory_for_prompt(build_preference_memory(session, user))

                for step in range(cfg.agent_max_tool_steps + 1):
                    # Refresh system instruction dynamically so checkout stage stays exact.
                    pending_now, _ = get_valid_pending_checkout(session, conversation.id, user)
                    system_instruction = build_system_instruction(
                        user,
                        pending_now,
                        latest_user_message=user_message,
                        prior_user_messages=prior_user_texts,
                        preference_summary=pref_summary,
                    )

                    turn: ModelTurnResult = await llm.generate(
                        system_instruction=system_instruction,
                        contents=contents,
                        function_declarations=declarations,
                    )

                    if not turn.tool_calls:
                        # Guarantee authoritative view_cart verification after every cart mutation.
                        if needs_cart_verification and step < cfg.agent_max_tool_steps:
                            yield _sse_event("tool_call", {"tool_name": "view_cart", "arguments": {}})
                            tv0 = time.monotonic()
                            vc_raw = await mcp_session.call_tool("view_cart", {})
                            vc_lat = int((time.monotonic() - tv0) * 1000)
                            vc_err, vc_parsed = parse_mcp_call_result(vc_raw)
                            vc_redacted = redact_sensitive(
                                vc_parsed, extra_secrets=tuple(secrets_to_redact)
                            )
                            vc_summary = _summarize_tool_result("view_cart", vc_redacted, vc_err)
                            vc_status = "error" if vc_err else "ok"
                            tool_traces.append(
                                ToolTraceItem(
                                    tool_name="view_cart",
                                    arguments={},
                                    status=vc_status,
                                    summary=vc_summary,
                                    latency_ms=vc_lat,
                                )
                            )
                            _persist_tool_message(
                                session,
                                conversation.id,
                                "view_cart",
                                {},
                                vc_redacted,
                                secrets_to_redact,
                            )
                            yield _sse_event(
                                "tool_result",
                                {
                                    "tool_name": "view_cart",
                                    "status": vc_status,
                                    "summary": vc_summary,
                                    "latency_ms": vc_lat,
                                },
                            )
                            needs_cart_verification = False
                            contents.append(
                                genai_types.Content(
                                    role="user",
                                    parts=[
                                        genai_types.Part.from_text(
                                            text=(
                                                "[Authoritative post-mutation view_cart result]: "
                                                + json.dumps(vc_redacted, ensure_ascii=False)
                                                + "\nReply concisely using ONLY these verified cart quantities and totals."
                                            )
                                        )
                                    ],
                                )
                            )
                            continue

                        reply_text = turn.text or (
                            "I couldn't generate a complete response. Please try rephrasing your request."
                        )
                        break

                    if step >= cfg.agent_max_tool_steps:
                        error_category = "TOOL_LOOP_LIMIT"
                        reply_text = (
                            "I reached the maximum number of tool steps for this request. "
                            "Please clarify or break your request into a smaller step."
                        )
                        yield _sse_event(
                            "error",
                            {"code": "TOOL_LOOP_LIMIT", "message": reply_text},
                        )
                        break

                    # Record assistant model content (with tool calls) for Gemini multi-step loop.
                    if turn.raw_content is not None:
                        contents.append(turn.raw_content)
                    else:
                        contents.append(
                            genai_types.Content(
                                role="model",
                                parts=[
                                    genai_types.Part.from_function_call(
                                        name=tc.name, args=tc.args
                                    )
                                    for tc in turn.tool_calls
                                ],
                            )
                        )

                    tool_response_parts: list[genai_types.Part] = []
                    for tc in turn.tool_calls:
                        tool_name = tc.name
                        raw_args = dict(tc.args or {})
                        safe_args = redact_sensitive(
                            raw_args, extra_secrets=tuple(secrets_to_redact)
                        )
                        call_sig = (tool_name, json.dumps(safe_args, sort_keys=True))

                        # Emit tool_call event (redacted!).
                        yield _sse_event(
                            "tool_call",
                            {"tool_name": tool_name, "arguments": safe_args},
                        )

                        # Guard against infinite duplicate tool calls inside one turn.
                        if call_sig in seen_calls:
                            blocked_payload = {
                                "error": {
                                    "code": "DUPLICATE_TOOL_CALL",
                                    "message": "Already executed this exact tool call in this turn; use the previous result.",
                                }
                            }
                            tool_traces.append(
                                ToolTraceItem(
                                    tool_name=tool_name,
                                    arguments=safe_args,
                                    status="blocked",
                                    summary=blocked_payload,
                                )
                            )
                            yield _sse_event(
                                "tool_result",
                                {"tool_name": tool_name, "status": "blocked", "summary": blocked_payload},
                            )
                            tool_response_parts.append(
                                genai_types.Part.from_function_response(
                                    name=tool_name, response=blocked_payload
                                )
                            )
                            continue
                        seen_calls.add(call_sig)

                        # Guard against repeated searches for unavailable dishes/categories.
                        if tool_name == "search_restaurants" and (
                            search_calls_made >= cfg.agent_max_search_calls
                            or zero_match_searches >= 2
                        ):
                            exhausted_payload = {
                                "error": {
                                    "code": "SEARCH_EXHAUSTED",
                                    "message": (
                                        "Search limit reached for this request because no matching "
                                        "restaurants/dishes were found or enough searches have already run. "
                                        "STOP calling search_restaurants and reply now with a clear, honest "
                                        "explanation plus any safe alternatives already retrieved. "
                                        "Never invent unavailable dishes."
                                    ),
                                }
                            }
                            tool_traces.append(
                                ToolTraceItem(
                                    tool_name=tool_name,
                                    arguments=safe_args,
                                    status="blocked",
                                    summary=exhausted_payload,
                                )
                            )
                            yield _sse_event(
                                "tool_result",
                                {
                                    "tool_name": tool_name,
                                    "status": "blocked",
                                    "summary": exhausted_payload,
                                },
                            )
                            tool_response_parts.append(
                                genai_types.Part.from_function_response(
                                    name=tool_name, response=exhausted_payload
                                )
                            )
                            continue

                        # ------------------------------------------------------------------
                        # HARD PYTHON CHECKOUT GATE (never relies solely on Gemini prompt)
                        # ------------------------------------------------------------------
                        call_args_for_mcp = dict(raw_args)
                        if tool_name == "place_order":
                            gate_error, injected_token, high_value_flag = _evaluate_place_order_gate(
                                session=session,
                                conversation_id=conversation.id,
                                user=user,
                                user_message=user_message,
                                preview_created_this_turn=preview_created_this_turn,
                                settings=cfg,
                            )
                            if gate_error is not None:
                                tool_traces.append(
                                    ToolTraceItem(
                                        tool_name=tool_name,
                                        arguments=safe_args,
                                        status="blocked",
                                        summary=gate_error,
                                    )
                                )
                                _persist_tool_message(
                                    session, conversation.id, tool_name, safe_args, gate_error, secrets_to_redact
                                )
                                yield _sse_event(
                                    "tool_result",
                                    {"tool_name": tool_name, "status": "blocked", "summary": gate_error},
                                )
                                tool_response_parts.append(
                                    genai_types.Part.from_function_response(
                                        name=tool_name, response=gate_error
                                    )
                                )
                                continue
                            # Inject decrypted confirmation ID ONLY in memory for this MCP call.
                            secrets_to_redact.append(injected_token)
                            call_args_for_mcp = {
                                "confirmation_id": injected_token,
                                "confirm_high_value": high_value_flag,
                            }

                        t0 = time.monotonic()
                        mcp_raw_result = await mcp_session.call_tool(tool_name, call_args_for_mcp)
                        latency_ms = int((time.monotonic() - t0) * 1000)
                        is_err, parsed = parse_mcp_call_result(mcp_raw_result)

                        # Capture & redact confirmation_id returned by preview_order immediately.
                        if tool_name == "preview_order" and not is_err and parsed.get("confirmation_id"):
                            issued_token = str(parsed["confirmation_id"])
                            secrets_to_redact.append(issued_token)
                            saved_pending = save_pending_checkout(
                                session,
                                conversation.id,
                                user,
                                parsed,
                                settings=cfg,
                            )
                            preview_created_this_turn = True
                            pending_view = to_pending_checkout_view(saved_pending)
                            if pending_view is not None:
                                yield _sse_event(
                                    "checkout_preview",
                                    pending_view.model_dump(mode="json"),
                                )

                        # Clear pending checkout on successful order or terminal preview error.
                        if tool_name == "place_order":
                            if not is_err:
                                order_placed = redact_sensitive(
                                    parsed, extra_secrets=tuple(secrets_to_redact)
                                )
                                clear_pending_checkout(session, conversation.id)
                            else:
                                err_code = (parsed.get("error") or {}).get("code")
                                if err_code in (
                                    "CONFIRMATION_EXPIRED",
                                    "CONFIRMATION_ALREADY_USED",
                                    "CART_CHANGED_SINCE_PREVIEW",
                                    "PRICE_CHANGED_SINCE_PREVIEW",
                                ):
                                    clear_pending_checkout(session, conversation.id)

                        redacted_parsed = redact_sensitive(
                            parsed, extra_secrets=tuple(secrets_to_redact)
                        )
                        summary = _summarize_tool_result(tool_name, redacted_parsed, is_err)
                        status_str = "error" if is_err else "ok"

                        if tool_name == "search_restaurants":
                            search_calls_made += 1
                            if not is_err and int(redacted_parsed.get("total_matches") or 0) == 0:
                                zero_match_searches += 1
                        elif (
                            tool_name == "add_to_cart"
                            and not is_err
                            and redacted_parsed.get("status") == "added"
                        ) or (
                            tool_name in ("update_cart_item", "remove_from_cart", "clear_cart")
                            and not is_err
                        ):
                            needs_cart_verification = True
                            # Allow fresh read-only view_cart after any mutation (still blocks duplicate mutations).
                            seen_calls.discard(("view_cart", "{}"))
                        elif tool_name in ("view_cart", "preview_order") and not is_err:
                            needs_cart_verification = False

                        tool_traces.append(
                            ToolTraceItem(
                                tool_name=tool_name,
                                arguments=safe_args,
                                status=status_str,
                                summary=summary,
                                latency_ms=latency_ms,
                            )
                        )
                        _persist_tool_message(
                            session,
                            conversation.id,
                            tool_name,
                            safe_args,
                            redacted_parsed,
                            secrets_to_redact,
                        )
                        yield _sse_event(
                            "tool_result",
                            {
                                "tool_name": tool_name,
                                "status": status_str,
                                "summary": summary,
                                "latency_ms": latency_ms,
                            },
                        )
                        tool_response_parts.append(
                            genai_types.Part.from_function_response(
                                name=tool_name,
                                response=redacted_parsed
                                if isinstance(redacted_parsed, dict)
                                else {"result": redacted_parsed},
                            )
                        )

                    contents.append(genai_types.Content(role="user", parts=tool_response_parts))
        except LLMClientError as exc:
            error_category = exc.category
            reply_text = exc.message
            yield _sse_event("error", {"code": exc.category, "message": exc.message})
        except BaseExceptionGroup as eg:
            found_llm = _find_llm_error(eg)
            if found_llm is not None:
                error_category = found_llm.category
                reply_text = found_llm.message
                yield _sse_event("error", {"code": found_llm.category, "message": found_llm.message})
            else:
                error_category = "ORCHESTRATION_ERROR"
                reply_text = "Sorry, something went wrong while processing your request. Please try again."
                logger.exception("agent_orchestration_error conversation_id=%s", conversation.id)
                yield _sse_event("error", {"code": error_category, "message": reply_text})
        except Exception:
            error_category = "ORCHESTRATION_ERROR"
            reply_text = "Sorry, something went wrong while processing your request. Please try again."
            logger.exception("agent_orchestration_error conversation_id=%s", conversation.id)
            yield _sse_event("error", {"code": error_category, "message": reply_text})

    # 5. Redact reply text & persist assistant message.
    safe_reply = str(redact_sensitive(reply_text, extra_secrets=tuple(secrets_to_redact)))
    for chunk in _chunk_text(safe_reply):
        yield _sse_event("text_delta", {"delta": chunk})

    needs_clarification = _looks_like_clarification(safe_reply) and order_placed is None
    if needs_clarification:
        yield _sse_event("clarification", {"question": safe_reply})

    assistant_row = Message(
        conversation_id=conversation.id,
        role="assistant",
        content=safe_reply,
        tool_calls_json=[t.model_dump() for t in tool_traces] if tool_traces else None,
    )
    session.add(assistant_row)
    conversation.updated_at = datetime.now(timezone.utc)
    session.add(conversation)
    session.commit()
    session.refresh(assistant_row)

    final_pending, _ = get_valid_pending_checkout(session, conversation.id, user)
    final_pending_view = to_pending_checkout_view(final_pending)
    total_latency_ms = int((time.monotonic() - start_time) * 1000)

    metrics = ChatMetrics(
        model=active_model_name,
        latency_ms=total_latency_ms,
        tool_call_count=len(tool_traces),
        error_category=error_category,
    )
    logger.info(
        "agent_turn_complete conversation_id=%s model=%s latency_ms=%d tool_calls=%d error_category=%s",
        conversation.id,
        metrics.model,
        metrics.latency_ms,
        metrics.tool_call_count,
        metrics.error_category,
    )

    response_payload = ChatResponse(
        conversation_id=conversation.id,
        message_id=assistant_row.id,
        reply=safe_reply,
        tool_traces=tool_traces,
        pending_checkout=final_pending_view,
        order_placed=order_placed,
        needs_clarification=needs_clarification,
        metrics=metrics,
    )
    yield _sse_event("message_complete", response_payload.model_dump(mode="json"))


def _evaluate_place_order_gate(
    *,
    session: Session,
    conversation_id: uuid.UUID,
    user: User,
    user_message: str,
    preview_created_this_turn: bool,
    settings: Settings,
) -> tuple[dict[str, Any] | None, str, bool]:
    """Deterministically gate place_order behind explicit multi-turn confirmations."""
    if preview_created_this_turn:
        return (
            {
                "error": {
                    "code": "CONFIRMATION_TURN_REQUIRED",
                    "message": (
                        "Cannot call place_order in the same turn as preview_order. "
                        "Show the preview summary and wait for a separate explicit user confirmation."
                    ),
                }
            },
            "",
            False,
        )

    pending, reason = get_valid_pending_checkout(session, conversation_id, user)
    if pending is None:
        msg = (
            f"The pending checkout preview is invalid ({reason}). Call view_cart and preview_order to create a fresh preview."
            if reason
            else "No pending order preview found. Call view_cart and preview_order first, then ask for confirmation."
        )
        return ({"error": {"code": "NO_PENDING_PREVIEW", "message": msg}}, "", False)

    if pending.requires_high_value_ack:
        if not pending.normal_confirmed:
            if is_explicit_order_confirmation(user_message):
                pending.normal_confirmed = True
                session.add(pending)
                session.commit()
                return (
                    {
                        "error": {
                            "code": "HIGH_VALUE_ACK_REQUIRED",
                            "message": (
                                f"Normal confirmation recorded, but this order total (₹{pending.total_amount}) "
                                "exceeds ₹2,000 or the user's saved budget. Ask for a SEPARATE explicit "
                                "high-value acknowledgement before calling place_order."
                            ),
                        }
                    },
                    "",
                    False,
                )
            return (
                {
                    "error": {
                        "code": "EXPLICIT_CONFIRMATION_REQUIRED",
                        "message": (
                            "User has not given unambiguous confirmation to place the order. "
                            "Ask the user to reply clearly (e.g., 'Yes, place my order')."
                        ),
                    }
                },
                "",
                False,
            )

        # Normal confirmation already recorded in a prior turn — now require separate HV ack!
        if not is_explicit_high_value_ack(user_message):
            return (
                {
                    "error": {
                        "code": "HIGH_VALUE_ACK_REQUIRED",
                        "message": (
                            f"Order total ₹{pending.total_amount} requires a separate explicit "
                            "high-value/budget acknowledgement (e.g., 'Yes, I acknowledge the high-value total')."
                        ),
                    }
                },
                "",
                False,
            )

        pending.high_value_acknowledged = True
        session.add(pending)
        session.commit()
        token = decrypt_pending_token(pending, settings=settings)
        return None, token, True

    # Normal (non-high-value) order requires explicit unambiguous confirmation.
    if not is_explicit_order_confirmation(user_message):
        return (
            {
                "error": {
                    "code": "EXPLICIT_CONFIRMATION_REQUIRED",
                    "message": (
                        "User message is not an unambiguous order confirmation "
                        "(vague replies like 'ok' or 'looks good' do not authorize placement). "
                        "Ask for explicit confirmation such as 'Yes, place my order'."
                    ),
                }
            },
            "",
            False,
        )

    pending.normal_confirmed = True
    session.add(pending)
    session.commit()
    token = decrypt_pending_token(pending, settings=settings)
    return None, token, False


def _persist_tool_message(
    session: Session,
    conversation_id: uuid.UUID,
    tool_name: str,
    safe_args: dict[str, Any],
    redacted_result: Any,
    secrets_to_redact: list[str],
) -> None:
    session.add(
        Message(
            conversation_id=conversation_id,
            role="tool",
            content=f"Tool call: {tool_name}",
            tool_name=tool_name,
            tool_calls_json=[{"name": tool_name, "arguments": safe_args}],
            tool_result_json=redact_sensitive(
                redacted_result if isinstance(redacted_result, dict) else {"result": redacted_result},
                extra_secrets=tuple(secrets_to_redact),
            ),
        )
    )
    session.commit()


async def run_chat(
    *,
    session: Session,
    user: User,
    bearer_token: str,
    user_message: str,
    conversation_id: uuid.UUID | None,
    fastapi_app: Any,
    settings: Settings | None = None,
) -> ChatResponse:
    """Execute one multi-turn Genie turn and return the final ChatResponse."""
    final_payload: dict[str, Any] | None = None
    async for event_type, data in run_chat_stream(
        session=session,
        user=user,
        bearer_token=bearer_token,
        user_message=user_message,
        conversation_id=conversation_id,
        fastapi_app=fastapi_app,
        settings=settings,
    ):
        if event_type == "message_complete":
            final_payload = data
    assert final_payload is not None
    return ChatResponse.model_validate(final_payload)
