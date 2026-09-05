"""Conversation (inbox) endpoints."""

from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.sentiment import ensure_conversation_sentiment
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Conversation, Message
from app.schemas import (
    ConversationRead,
    ConversationWithMessages,
    MessageCreate,
    MessageRead,
)

log = structlog.get_logger()

router = APIRouter()


@router.get("", response_model=list[ConversationRead])
async def list_conversations(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = 50,
    lead_id: UUID | None = None,
) -> list[Conversation]:
    """List recent conversations for this business, newest first."""
    stmt = select(Conversation).where(Conversation.business_id == user.business_id)
    if lead_id is not None:
        stmt = stmt.where(Conversation.lead_id == lead_id)
    stmt = (
        stmt.options(selectinload(Conversation.customer), selectinload(Conversation.messages))
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.get("/{conversation_id}", response_model=ConversationWithMessages)
async def get_conversation(
    conversation_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Conversation:
    """Get a single conversation with its full message thread."""
    stmt = (
        select(Conversation)
        .where(
            Conversation.id == conversation_id,
            Conversation.business_id == user.business_id,
        )
        .options(selectinload(Conversation.customer), selectinload(Conversation.messages))
    )
    result = await db.execute(stmt)
    conversation = result.scalar_one_or_none()
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    # Lazy scoring: web chat has no "conversation ended" event, so opening the
    # thread is our reliable moment to score it. Idempotent (skips when the
    # stored read is newer than the last message) and swallows errors, so a
    # flaky LLM call can never break the inbox. Same shape as the lazy summary
    # backfill in leads.py.
    try:
        await ensure_conversation_sentiment(db, conversation)
    except Exception as exc:
        log.warning(
            "get_conversation.sentiment_error",
            conversation_id=str(conversation_id),
            error=str(exc),
        )
    return conversation


@router.post(
    "/{conversation_id}/messages",
    response_model=MessageRead,
    status_code=status.HTTP_201_CREATED,
)
async def post_message(
    conversation_id: UUID,
    payload: MessageCreate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Message:
    """Append a message to a conversation. Owner takeover lives here."""
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    message = Message(
        conversation_id=conversation_id,
        direction=payload.direction,
        sender_type=payload.sender_type,
        body=payload.body,
        tool_calls_json=payload.tool_calls_json,
    )
    db.add(message)
    await db.flush()
    await db.refresh(message)
    return message
