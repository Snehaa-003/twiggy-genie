"""Configurable Google GenAI (Gemini) client wrapper with clean error mapping."""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field
from typing import Any, Protocol

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from app.config import Settings

logger = logging.getLogger("twiggy_genie.gemini")

_TRANSIENT_HTTP_CODES = {429, 500, 502, 503, 504}
_TRANSIENT_MSG_MARKERS = (
    "unavailable",
    "overloaded",
    "resource_exhausted",
    "rate limit",
    "quota",
    "temporarily",
    "deadline_exceeded",
    "internal error",
    "connection reset",
)


def _is_transient_api_error(exc: genai_errors.APIError) -> bool:
    code = getattr(exc, "code", None)
    if code in _TRANSIENT_HTTP_CODES:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in _TRANSIENT_MSG_MARKERS)


def _is_quota_error(exc: genai_errors.APIError) -> bool:
    code = getattr(exc, "code", None)
    msg = str(exc).lower()
    return code == 429 or "quota" in msg or "resource_exhausted" in msg


@dataclass(frozen=True)
class ModelToolCall:
    """Normalized function call emitted by the LLM."""

    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelTurnResult:
    """Normalized single-step response from Gemini (or a mocked test double)."""

    text: str = ""
    tool_calls: list[ModelToolCall] = field(default_factory=list)
    raw_content: Any = None


class LLMClientError(Exception):
    """Classified error raised by the Gemini client wrapper."""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category
        self.message = message


class GeminiClientProtocol(Protocol):
    """Minimal protocol implemented by both real GeminiClient and pytest mocks."""

    model_name: str

    async def generate(
        self,
        *,
        system_instruction: str,
        contents: list[Any],
        function_declarations: list[genai_types.FunctionDeclaration],
    ) -> ModelTurnResult: ...


def _is_placeholder_key(key: str | None) -> bool:
    if not key:
        return True
    cleaned = key.strip()
    return not cleaned or cleaned.startswith("replace-with-")


class GeminiClient:
    """Production wrapper around the official ``google-genai`` SDK."""

    def __init__(self, settings: Settings) -> None:
        if _is_placeholder_key(settings.gemini_api_key):
            raise LLMClientError(
                "CONFIG_ERROR",
                "GEMINI_API_KEY is not configured on the backend.",
            )
        self.model_name = settings.gemini_model
        self._timeout_seconds = settings.gemini_timeout_seconds
        self._max_retries = settings.gemini_max_retries
        self._retry_base_seconds = settings.gemini_retry_base_seconds
        self._client = genai.Client(api_key=settings.gemini_api_key)

    async def generate(
        self,
        *,
        system_instruction: str,
        contents: list[Any],
        function_declarations: list[genai_types.FunctionDeclaration],
    ) -> ModelTurnResult:
        config = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[genai_types.Tool(function_declarations=function_declarations)]
            if function_declarations
            else None,
            temperature=0.2,
        )

        def _call_sync():
            return self._client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=config,
            )

        # Bounded retry/backoff ONLY for this stateless LLM generation call.
        # State-mutating MCP tools are executed outside this loop and are never retried.
        response = None
        total_attempts = 1 + self._max_retries
        for attempt in range(total_attempts):
            try:
                response = await asyncio.wait_for(
                    asyncio.to_thread(_call_sync),
                    timeout=self._timeout_seconds,
                )
                break
            except TimeoutError as exc:
                if attempt + 1 < total_attempts:
                    delay = self._retry_base_seconds * (2 ** attempt) + random.uniform(0.0, 0.35)
                    logger.warning(
                        "gemini_transient_retry attempt=%d/%d category=TIMEOUT delay_s=%.2f",
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise LLMClientError(
                    "TIMEOUT",
                    "Gemini API request timed out. Please try again.",
                ) from exc
            except genai_errors.APIError as exc:
                is_quota = _is_quota_error(exc)
                if _is_transient_api_error(exc) and attempt + 1 < total_attempts:
                    delay = self._retry_base_seconds * (2 ** attempt) + random.uniform(0.0, 0.35)
                    logger.warning(
                        "gemini_transient_retry attempt=%d/%d code=%s delay_s=%.2f",
                        attempt + 1,
                        total_attempts,
                        getattr(exc, "code", None),
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                if is_quota:
                    raise LLMClientError(
                        "QUOTA_EXCEEDED",
                        "Gemini API quota has been temporarily exceeded. Please wait and retry.",
                    ) from exc
                raise LLMClientError(
                    "API_ERROR",
                    "Gemini API returned an unexpected error. Please try again.",
                ) from exc
            except Exception as exc:
                raise LLMClientError(
                    "API_ERROR",
                    "Unable to reach Gemini API right now. Please try again.",
                ) from exc

        try:
            candidates = getattr(response, "candidates", None) or []
            if not candidates or not getattr(candidates[0], "content", None):
                return ModelTurnResult(text="", tool_calls=[], raw_content=None)

            content = candidates[0].content
            parts = getattr(content, "parts", None) or []
            text_chunks: list[str] = []
            calls: list[ModelToolCall] = []

            for part in parts:
                part_text = getattr(part, "text", None)
                if part_text:
                    text_chunks.append(part_text)
                fc = getattr(part, "function_call", None)
                if fc is not None and getattr(fc, "name", None):
                    raw_args = getattr(fc, "args", None) or {}
                    if not isinstance(raw_args, dict):
                        raise LLMClientError(
                            "MALFORMED_RESPONSE",
                            "Gemini returned malformed tool arguments.",
                        )
                    calls.append(ModelToolCall(name=str(fc.name), args=dict(raw_args)))

            return ModelTurnResult(
                text="".join(text_chunks).strip(),
                tool_calls=calls,
                raw_content=content,
            )
        except LLMClientError:
            raise
        except Exception as exc:
            raise LLMClientError(
                "MALFORMED_RESPONSE",
                "Gemini returned an unreadable response.",
            ) from exc
