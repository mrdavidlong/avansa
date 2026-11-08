"""Conversation (inbox) endpoints."""

from datetime import UTC, datetime
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.sentiment import ensure_conversation_sentiment
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import AlertRecipient, Conversation, Message
from app.schemas import (
    ChatReplyCreate,
    ConversationRead,
    ConversationUpdate,
    ConversationWithMessages,
    MessageCreate,
    MessageRead,
)
from app.services.takeover import hand_back, human_reply, join

log = structlog.get_logger()

router = APIRouter()


@router.get("", response_model=list[ConversationRead])
async def list_conversations(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = 50,
    lead_id: UUID | None = None,
    escalation_status: str | None = None,
) -> list[ConversationRead]:
    """List recent conversations for this business, newest first.

    ``escalation_status`` is an unvalidated string, not the ``ConversationUpdate``
    Literal: a bogus filter value should return an empty list, not 422 an
    otherwise-working Inbox page over a typo'd query param. Same spirit for
    rows: a conversation with a ``channel`` value outside the known set
    (stale/bad data, not something current code writes) is skipped and
    logged rather than 500ing the whole list for every conversation in the
    business.
    """
    stmt = select(Conversation).where(Conversation.business_id == user.business_id)
    if lead_id is not None:
        stmt = stmt.where(Conversation.lead_id == lead_id)
    if escalation_status is not None:
        stmt = stmt.where(Conversation.escalation_status == escalation_status)
    stmt = (
        stmt.options(selectinload(Conversation.customer), selectinload(Conversation.messages))
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    conversations = []
    for row in result.scalars().all():
        try:
            conversations.append(ConversationRead.model_validate(row))
        except ValidationError as exc:
            log.warning(
                "conversations.list.invalid_row",
                conversation_id=row.id,
                channel=row.channel,
                error=str(exc),
            )
    return conversations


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


@router.patch("/{conversation_id}", response_model=ConversationRead)
async def update_conversation(
    conversation_id: UUID,
    payload: ConversationUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Conversation:
    """Owner resolves or reopens an escalation from the Inbox.

    The only field this accepts today is ``escalation_status``; there is
    nothing else on a conversation an owner can edit through this endpoint.
    """
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    conversation.escalation_status = payload.escalation_status
    # Unlike ensure_conversation_sentiment's write, updated_at is deliberately
    # left to its normal onupdate here: an owner resolving an escalation is
    # real activity, not a derived read, so bumping it to the top of the
    # updated_at-sorted Inbox is correct (contrast api/agents/sentiment.py's
    # pin, which exists precisely because scoring is NOT activity).
    if payload.escalation_status == "handled":
        conversation.escalation_handled_at = datetime.now(UTC)
    else:
        conversation.escalation_handled_at = None

    await db.flush()
    # Targeted refresh only, per tasks/lessons.md L19: escalation_status and
    # escalation_handled_at were just set in Python and are still valid — only
    # updated_at needs a refetch, since its onupdate=func.now() is server-side
    # and the flush above expired it. A bare db.refresh(conversation) would
    # also touch `customer` (lazy="raise") and trade this bug for that one.
    await db.refresh(conversation, attribute_names=["updated_at"])
    return conversation


# Shown to the customer when a signed-in user who isn't on the alert list
# takes over ("A team member from Mike's HVAC joined the chat").
DEFAULT_TEAM_NAME = "A team member"


async def _chat_conversation(
    db: AsyncSession, user: AuthUser, conversation_id: UUID
) -> Conversation:
    """The caller's business's web chat conversation, or 404; 409 if it isn't a web chat."""
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    if conversation.channel != "chat":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Only a web chat can be taken over."
        )
    return conversation


async def _display_name(db: AsyncSession, user: AuthUser) -> str:
    """The name the customer sees: the user's name on the alert list (matched by email), else DEFAULT_TEAM_NAME."""
    name = await db.scalar(
        select(AlertRecipient.name).where(
            AlertRecipient.business_id == user.business_id,
            AlertRecipient.email == (user.email or "").lower(),
        )
    )
    return name or DEFAULT_TEAM_NAME


@router.post("/{conversation_id}/takeover", response_model=ConversationRead)
async def take_over_chat(
    conversation_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Conversation:
    """Join a web chat from the Inbox; the AI stays silent until handed back.

    Errors: 404 for another business's conversation; 409 when it isn't a web
    chat or someone else is already in it.
    """
    conversation = await _chat_conversation(db, user, conversation_id)
    result = await join(db, conversation, await _display_name(db, user))
    if not result.joined:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{result.taken_over_by} is already in the chat.",
        )
    log.info("chat.taken_over", conversation_id=str(conversation.id), via="inbox")
    await db.refresh(conversation)
    return conversation


@router.post("/{conversation_id}/handback", response_model=ConversationRead)
async def hand_back_chat(
    conversation_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Conversation:
    """Hand the chat back to the AI. Any signed-in user of the business may, so a forgotten takeover can always be ended."""
    conversation = await _chat_conversation(db, user, conversation_id)
    await hand_back(db, conversation)
    log.info("chat.handed_back", conversation_id=str(conversation.id), via="inbox")
    await db.refresh(conversation)
    return conversation


@router.post(
    "/{conversation_id}/reply", response_model=MessageRead, status_code=status.HTTP_201_CREATED
)
async def reply_to_chat(
    conversation_id: UUID,
    payload: ChatReplyCreate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Message:
    """The Inbox's quick reply into a web chat. Takes the chat over first, so the AI and the person never both answer.

    Errors: 404/409 as for takeover (someone else in the chat is a 409);
    422 for an empty or too-long reply.
    """
    conversation = await _chat_conversation(db, user, conversation_id)
    name = await _display_name(db, user)
    if conversation.taken_over_by is None:
        await join(db, conversation, name)
    elif conversation.taken_over_via is not None:
        # Someone joined through their claim link; the Inbox doesn't talk over them.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{conversation.taken_over_by} is already in the chat.",
        )
    try:
        return await human_reply(db, conversation, conversation.taken_over_by or name, payload.body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
