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

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models import Customer, Message
from app.schemas import ClaimMessage, ClaimResponse, ClaimView
from app.services.claims import ResolvedClaim, claim, resolve
from app.services.escalation import conversation_url
from app.services.owner_notifications import notify_claimed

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
