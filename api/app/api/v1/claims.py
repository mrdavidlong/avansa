"""The claim page's API: open an escalation from an alert link and take it.

  GET  /api/v1/claims/{token}        → what the claim page shows
  POST /api/v1/claims/{token}/claim  → "I'll take it"

No login on purpose: the person tapped a link in their own text or email,
often at night on a phone. The random token in the link is the
authorization, and it reaches only its own conversation
(app.services.claims). Customer details are returned only while the
escalation is open; once handled or expired, the page shows just that.
An unknown token is a 404, indistinguishable from a wrong guess.
"""

from __future__ import annotations

from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models import Customer, Message
from app.schemas import (
    ChatPolledMessage,
    ChatPollResponse,
    ClaimMessage,
    ClaimReply,
    ClaimResponse,
    ClaimView,
)
from app.services.claims import ResolvedClaim, claim, resolve
from app.services.escalation import conversation_url
from app.services.owner_notifications import notify_claimed
from app.services.takeover import (
    POLL_OVERLAP,
    hand_back,
    human_reply,
    join,
    messages_after,
    visitor_online,
)

log = structlog.get_logger()
router = APIRouter()

# How many of the latest messages the claim page shows for context.
_RECENT_MESSAGES = 6


async def _resolve_or_404(db: AsyncSession, token: str) -> ResolvedClaim:
    resolved = await resolve(db, token)
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This link isn't valid.")
    return resolved


async def _view(db: AsyncSession, resolved: ResolvedClaim) -> ClaimView:
    conversation, business = resolved.conversation, resolved.business
    base = {"business_name": business.name, "you": resolved.link.recipient_name}
    if not resolved.is_usable:
        return ClaimView(status="closed", claimed_by=conversation.escalation_claimed_by, **base)
    customer = (
        await db.get(Customer, conversation.customer_id) if conversation.customer_id else None
    )
    # Oldest first, the same order the Inbox uses, then keep the last few.
    # Not "newest first, then reverse": a phone transcript is saved in one
    # transaction, so its messages share a timestamp, and reversing a tie
    # puts the AI's reply before the customer's message (BACKLOG).
    rows = await db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at)
    )
    messages = [
        ClaimMessage(sender_type=m.sender_type, body=m.body, created_at=m.created_at)
        for m in rows.all()
        if m.body
    ][-_RECENT_MESSAGES:]
    claimed_by = conversation.escalation_claimed_by
    return ClaimView(
        customer_in_chat=visitor_online(conversation),
        taken_over_by=conversation.taken_over_by,
        in_chat_you=(
            conversation.taken_over_by is not None
            and conversation.taken_over_via == resolved.link.id
        ),
        status="claimed" if claimed_by else "open",
        claimed_by=claimed_by,
        claimed_by_you=conversation.escalation_claimed_via == resolved.link.id,
        customer_name=(customer.name if customer else None) or conversation.captured_name,
        customer_phone=customer.phone if customer else None,
        reason=conversation.escalation_reason,
        emergency=conversation.escalation_trigger == "emergency",
        channel=conversation.channel,
        recent_messages=messages,
        inbox_url=conversation_url(conversation),
        **base,
    )


@router.get("/{token}", response_model=ClaimView)
async def get_claim(token: str, db: AsyncSession = Depends(get_db)) -> ClaimView:
    """The escalation behind a claim link."""
    return await _view(db, await _resolve_or_404(db, token))


@router.post("/{token}/claim", response_model=ClaimResponse)
async def take_claim(token: str, db: AsyncSession = Depends(get_db)) -> ClaimResponse:
    """Claim the escalation for this link's person. The first tap wins; everyone else is told.

    Returns 200 with `result`: "claimed" (now yours), "already_yours",
    "taken" (someone else has it; `claimed_by` says who) or "closed".
    """
    resolved = await _resolve_or_404(db, token)
    outcome = await claim(db, resolved)
    if outcome.status == "claimed":
        view = await _view(db, resolved)
        await notify_claimed(
            db, resolved.business, resolved.conversation, resolved.link, view.customer_name
        )
        log.info(
            "escalation.claimed",
            conversation_id=str(resolved.conversation.id),
            claimed_by=outcome.claimed_by,
        )
    view = await _view(db, resolved)
    return ClaimResponse(result=outcome.status, **view.model_dump())


def _require_chat_and_claimer(resolved: ResolvedClaim) -> None:
    """Joining or replying needs: an open web chat escalation that this link's person claimed.

    Errors: 409 when it's closed, not a web chat, or claimed by someone else.
    """
    conversation = resolved.conversation
    if not resolved.is_usable:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This request is closed.")
    if conversation.channel != "chat":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Only a web chat can be joined."
        )
    if conversation.escalation_claimed_via != resolved.link.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{conversation.escalation_claimed_by or 'Someone else'} is handling this.",
        )


@router.post("/{token}/join", response_model=ClaimView)
async def join_chat(token: str, db: AsyncSession = Depends(get_db)) -> ClaimView:
    """Join the customer's web chat: claims it first if nobody has, then pauses the AI.

    Errors: 404 unknown link; 409 when closed, not a chat, claimed by someone
    else, or someone else is already in the chat.
    """
    resolved = await _resolve_or_404(db, token)
    if resolved.conversation.escalation_claimed_by is None:
        outcome = await claim(db, resolved)
        if outcome.status == "claimed":
            view = await _view(db, resolved)
            await notify_claimed(
                db, resolved.business, resolved.conversation, resolved.link, view.customer_name
            )
    _require_chat_and_claimer(resolved)
    result = await join(
        db, resolved.conversation, resolved.link.recipient_name, via=resolved.link.id
    )
    if not result.joined:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{result.taken_over_by} is already in the chat.",
        )
    log.info("chat.taken_over", conversation_id=str(resolved.conversation.id), via="claim_link")
    return await _view(db, resolved)


@router.get("/{token}/messages", response_model=ChatPollResponse)
async def chat_messages(
    token: str, after: datetime | None = None, db: AsyncSession = Depends(get_db)
) -> ChatPollResponse:
    """Every message (customer's too) since `after`, for the person in the chat. 409 unless they claimed it."""
    resolved = await _resolve_or_404(db, token)
    _require_chat_and_claimer(resolved)
    server_time = datetime.now(UTC) - POLL_OVERLAP
    messages = await messages_after(db, resolved.conversation, after, include_customer=True)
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
        human=resolved.conversation.taken_over_by,
        server_time=server_time,
    )


@router.post(
    "/{token}/messages", response_model=ChatPolledMessage, status_code=status.HTTP_201_CREATED
)
async def reply_in_chat(
    token: str, payload: ClaimReply, db: AsyncSession = Depends(get_db)
) -> ChatPolledMessage:
    """Send a reply to the customer's chat. Only the person who joined through this link may reply.

    Errors: 409 when they aren't the one in the chat (join first); 422 for an
    empty or too-long reply.
    """
    resolved = await _resolve_or_404(db, token)
    _require_chat_and_claimer(resolved)
    if resolved.conversation.taken_over_via != resolved.link.id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Join the chat first.")
    try:
        message = await human_reply(
            db, resolved.conversation, resolved.link.recipient_name, payload.body
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    return ChatPolledMessage(
        id=str(message.id),
        sender_type=message.sender_type,
        sender_name=message.sender_name,
        body=message.body,
        created_at=message.created_at,
    )


@router.post("/{token}/hand-back", response_model=ClaimView)
async def hand_back_chat(token: str, db: AsyncSession = Depends(get_db)) -> ClaimView:
    """Leave the chat; the AI answers the customer's next message. 409 unless this link's person is in it."""
    resolved = await _resolve_or_404(db, token)
    if resolved.conversation.taken_over_via != resolved.link.id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="You're not in this chat.")
    await hand_back(db, resolved.conversation)
    log.info("chat.handed_back", conversation_id=str(resolved.conversation.id), via="claim_link")
    return await _view(db, resolved)
