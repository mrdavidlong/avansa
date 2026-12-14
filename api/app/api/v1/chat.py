"""Public chat endpoint — called by the embeddable web widget.

No auth required: the widget identifies the business via `business_id` in the
request body. A real auth scheme (e.g. public API key per business) will be
added before GA.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import run_chat_turn
from app.core.database import get_db
from app.models import Agent, Business, Conversation, Message
from app.schemas import (
    ChatConfigRead,
    ChatMessageRequest,
    ChatMessageResponse,
    ChatPolledMessage,
    ChatPollResponse,
)
from app.services.caller_type_jobs import schedule_chat_caller_type
from app.services.chat_limits import MAX_MESSAGE_CHARS, limit_reply
from app.services.takeover import POLL_OVERLAP, messages_after, note_visit_and_check_wait

log = structlog.get_logger()
router = APIRouter()


async def _opening_message(db: AsyncSession, business: Business) -> str:
    """Resolve the configured concierge greeting for a business.

    Single source of truth for both the widget's `/config` call and the
    greeting we persist as the first message of a new conversation, so the
    saved transcript matches what the customer actually saw.
    """
    result = await db.execute(
        select(Agent)
        .where(
            Agent.business_id == business.id,
            Agent.type == "concierge",
        )
        .order_by(Agent.updated_at.desc(), Agent.created_at.desc())
    )
    agent = result.scalars().first()
    return (
        agent.opening_message
        if agent and agent.opening_message
        else f"Hi, you've reached {business.name}. How can I help you today?"
    )


@router.get("/config", response_model=ChatConfigRead, status_code=status.HTTP_200_OK)
async def chat_config(
    business_id: str,
    db: AsyncSession = Depends(get_db),
) -> ChatConfigRead:
    """Return public chat widget configuration for a business."""
    try:
        business_uuid = uuid.UUID(business_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid business_id"
        )

    business = await db.get(Business, business_uuid)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")

    return ChatConfigRead(opening_message=await _opening_message(db, business))


@router.post("/message", response_model=ChatMessageResponse, status_code=status.HTTP_200_OK)
async def chat_message(
    payload: ChatMessageRequest,
    db: AsyncSession = Depends(get_db),
) -> ChatMessageResponse:
    """Accept a message from the chat widget and return an AI-generated reply."""
    # Validate business exists.
    try:
        business_uuid = uuid.UUID(payload.business_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid business_id"
        )

    business = await db.get(Business, business_uuid)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")

    # Get or create conversation.
    saved_ids: list[str] = []  # every message this turn saves, for ChatMessageResponse.message_ids
    if payload.conversation_id:
        try:
            conv_uuid = uuid.UUID(payload.conversation_id)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid conversation_id"
            )
        conversation = await db.get(Conversation, conv_uuid)
        if conversation is None or conversation.business_id != business_uuid:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found"
            )
    else:
        conversation = Conversation(
            business_id=business_uuid,
            channel="chat",
            status="open",
        )
        db.add(conversation)
        await db.flush()
        await db.refresh(conversation)

        # Persist the opening greeting the widget showed as the first message,
        # so the saved transcript starts where the customer's view did.
        greeting = Message(
            conversation_id=conversation.id,
            direction="out",
            sender_type="ai",
            body=await _opening_message(db, business),
        )
        db.add(greeting)
        await db.flush()
        saved_ids.append(str(greeting.id))

    # Load prior messages so the agent can reconstruct conversation history.
    prior_result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at)
    )
    prior_messages = prior_result.scalars().all()

    # Persist the inbound message before calling the agent.
    inbound = Message(
        conversation_id=conversation.id,
        direction="in",
        sender_type="customer",
        # Shortened because the whole chat is sent to the AI again on every turn.
        body=payload.message[:MAX_MESSAGE_CHARS],
    )
    db.add(inbound)
    await db.flush()
    saved_ids.append(str(inbound.id))
    # Classify what kind of visitor this was once the chat goes quiet (Contacts M2).
    await schedule_chat_caller_type(db, conversation)

    # A person has taken over this chat: the AI stays silent and their reply
    # reaches the widget through GET /chat/messages.
    if conversation.taken_over_by:
        log.info("chat.message_during_takeover", conversation_id=str(conversation.id))
        return ChatMessageResponse(
            reply=None,
            conversation_id=str(conversation.id),
            human=conversation.taken_over_by,
            message_ids=saved_ids,
        )

    # Run the agent runtime — this is where Claude does its work.
    reply_body = await limit_reply(db, business, conversation, payload.message)
    if reply_body is None:
        reply_body = await run_chat_turn(
            business_id=str(business_uuid),
            conversation_id=str(conversation.id),
            user_message=payload.message,
            prior_messages=list(prior_messages),
            db=db,
        )

    # Persist the outbound AI message.
    outbound = Message(
        conversation_id=conversation.id,
        direction="out",
        sender_type="ai",
        body=reply_body,
    )
    db.add(outbound)
    await db.flush()

    log.info(
        "chat.message",
        business_id=str(business_uuid),
        conversation_id=str(conversation.id),
        reply_len=len(reply_body),
    )

    return ChatMessageResponse(
        reply=reply_body,
        conversation_id=str(conversation.id),
        message_ids=[*saved_ids, str(outbound.id)],
    )


@router.get("/messages", response_model=ChatPollResponse)
async def chat_poll(
    business_id: str,
    conversation_id: str,
    after: datetime | None = None,
    include_customer: bool = False,
    db: AsyncSession = Depends(get_db),
) -> ChatPollResponse:
    """The widget's check for new messages, every few seconds while open.

    Returns AI and team messages saved at or after `after` (the widget skips
    ids it already shows) and who, if anyone, has taken over the chat.
    `include_customer=true` also returns the customer's own messages: the
    widget asks for that once, with no `after`, to show the whole chat again
    when the visitor moves to another page of the business's site (the
    widget reloads on every page and resumes the conversation it saved). Also
    records that the customer is still on the page, and posts the "nobody
    could join" message when a promised person never joined
    (app.services.takeover). Same access rule as POST /message: the
    conversation id, which only this widget knows, plus its business id.

    Errors: 422 for a malformed id; 404 when the conversation isn't this
    business's web chat.
    """
    try:
        business_uuid, conv_uuid = uuid.UUID(business_id), uuid.UUID(conversation_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid id"
        ) from None
    conversation = await db.get(Conversation, conv_uuid)
    if (
        conversation is None
        or conversation.business_id != business_uuid
        or conversation.channel != "chat"
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    # The cursor handed back overlaps by POLL_OVERLAP: Postgres stamps a row
    # with its transaction's *start* time, so a reply whose transaction began
    # just before this check but committed just after it would otherwise fall
    # behind the cursor and never show. The widget drops ids it already has.
    server_time = datetime.now(UTC) - POLL_OVERLAP
    await note_visit_and_check_wait(db, conversation)
    messages = await messages_after(db, conversation, after, include_customer=include_customer)
    return ChatPollResponse(
        messages=[
            ChatPolledMessage(
                id=str(m.id),
                sender_type=m.sender_type,
                sender_name=m.sender_name,
                body=m.body,
                created_at=m.created_at,
            )
            for m in messages
        ],
        human=conversation.taken_over_by,
        server_time=server_time,
    )
