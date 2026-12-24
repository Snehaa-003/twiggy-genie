"""Authenticated Genie chat & conversation REST/SSE endpoints."""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.agent.orchestrator import (
    delete_conversation,
    get_conversation_detail,
    list_conversations,
    run_chat,
    run_chat_stream,
)
from app.api.deps import _extract_bearer_token, get_current_user
from app.config import Settings, get_settings
from app.db.models import User
from app.db.session import get_db
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ConversationDetailResponse,
    ConversationListResponse,
)

router = APIRouter(prefix="/api/chat", tags=["chat"])


@router.post("", response_model=ChatResponse)
async def post_chat(
    request: Request,
    payload: ChatRequest,
    authorization: str | None = Header(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ChatResponse:
    """Submit a natural-language message to Genie and return a structured reply."""
    bearer_token = _extract_bearer_token(authorization)
    return await run_chat(
        session=db,
        user=user,
        bearer_token=bearer_token,
        user_message=payload.message,
        conversation_id=payload.conversation_id,
        fastapi_app=request.app,
        settings=settings,
    )


@router.post("/stream")
async def post_chat_stream(
    request: Request,
    payload: ChatRequest,
    authorization: str | None = Header(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    """Stream Genie responses and tool-call lifecycle events via Server-Sent Events (SSE)."""
    bearer_token = _extract_bearer_token(authorization)

    async def event_generator():
        async for event_type, data in run_chat_stream(
            session=db,
            user=user,
            bearer_token=bearer_token,
            user_message=payload.message,
            conversation_id=payload.conversation_id,
            fastapi_app=request.app,
            settings=settings,
        ):
            encoded = json.dumps(data, ensure_ascii=False)
            yield f"event: {event_type}\ndata: {encoded}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/conversations", response_model=ConversationListResponse)
def get_conversations(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationListResponse:
    """List paginated conversations owned strictly by the authenticated user."""
    return list_conversations(db, user, limit=limit, offset=offset)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailResponse)
def get_conversation(
    conversation_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationDetailResponse:
    """Retrieve an owned conversation and its redacted message history."""
    return get_conversation_detail(db, user, conversation_id)


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_conversation(
    conversation_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Delete an owned conversation and its messages/pending checkout state."""
    delete_conversation(db, user, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
