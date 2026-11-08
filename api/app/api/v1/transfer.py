"""Twilio call scripts (TwiML) for a live transfer, after transfer_to_team hands the call over.

  POST /api/v1/transfer/{conversation_id}/start          → "Connecting you…", ring person 1
  POST /api/v1/transfer/{conversation_id}/screen         → (the team member's leg) "…Press 1 to take it"
  POST /api/v1/transfer/{conversation_id}/screen-result  → pressed 1: connect; otherwise hang up their leg
  POST /api/v1/transfer/{conversation_id}/after          → that ring ended: done, next person, or fallback

How it fits together (app.services.live_transfer): each person is rung with
<Dial timeout=RING_SECONDS>. Their leg first plays the screening message
(<Number url=screen>); only pressing 1 connects them, so voicemail never
does. When the ring ends, Twilio calls `after`, which rings the next person,
or, when everyone has been tried, tells the caller the team was alerted and
sends the urgent alert.

Every request is checked with Twilio's signature, like the SMS webhooks. The
conversation id in the path only selects which transfer; the signature is
what proves the request came from Twilio.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID
from xml.sax.saxutils import escape, quoteattr

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.sms import _public_url, _verify_twilio_signature
from app.core.config import settings
from app.core.database import get_db
from app.models import AlertRecipient, Business, Conversation, Customer
from app.services.alert_recipients import can_text
from app.services.escalation import alert_team_now
from app.services.live_transfer import (
    RING_SECONDS,
    SCREEN_SECONDS,
    save_transfer_state,
    transfer_state,
)
from app.services.sms import send_sms

log = structlog.get_logger()
router = APIRouter()

_INTRO = "Connecting you to the on-call team now. This can take a minute or two, so please stay on the line."
_FALLBACK = (
    "Sorry, I couldn't reach anyone on the team right now. I've sent them an urgent alert, "
    "and someone will call you back as soon as possible. Goodbye."
)


def _twiml(body: str) -> Response:
    return Response(content=f"<Response>{body}</Response>", media_type="application/xml")


def _url(conversation_id: UUID, action: str, step: int) -> str:
    """Absolute URL of one of this router's endpoints, as Twilio must request it."""
    base = (settings.webhook_url or "").rstrip("/")
    return f"{base}/api/v1/transfer/{conversation_id}/{action}?step={step}"


async def _verified_form(request: Request) -> dict[str, str]:
    """The Twilio form fields, after checking the request's signature (401 if it fails)."""
    form = {key: str(value) for key, value in (await request.form()).items()}
    if not _verify_twilio_signature(
        _public_url(request), form, request.headers.get("X-Twilio-Signature")
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")
    return form


async def _load(db: AsyncSession, conversation_id: UUID) -> tuple[Conversation, Business]:
    """The conversation and its business; 404 if either is missing or it has no transfer."""
    conversation = await db.get(Conversation, conversation_id)
    business = await db.get(Business, conversation.business_id) if conversation else None
    if conversation is None or business is None or not transfer_state(conversation):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No transfer for this call"
        )
    return conversation, business


async def _customer_name(db: AsyncSession, conversation: Conversation) -> str | None:
    if conversation.customer_id is None:
        return conversation.captured_name
    customer = await db.get(Customer, conversation.customer_id)
    return (customer.name if customer else None) or conversation.captured_name


async def _ring(
    db: AsyncSession,
    conversation: Conversation,
    business: Business,
    step: int,
    caller_id: str,
) -> str:
    """TwiML that rings person `step`, after texting them a heads-up; or the fallback when nobody is left."""
    state = transfer_state(conversation)
    people = state.get("people") or []
    who = await _customer_name(db, conversation) or "A caller"
    if step >= len(people):
        state["status"] = "nobody_answered"
        save_transfer_state(conversation, state)
        await alert_team_now(db, business, conversation, await _customer_name(db, conversation))
        await db.commit()
        log.info("live_transfer.nobody_answered", conversation_id=str(conversation.id))
        return f"<Say>{escape(_FALLBACK)}</Say><Hangup/>"

    person = people[step]
    recipient = await db.get(AlertRecipient, UUID(person["id"]))
    if recipient is not None and can_text(recipient):
        # The heads-up: they know what's ringing before they answer.
        heads_up = (
            f"{business.name}: incoming Avansa transfer from {who} - "
            f"{state.get('reason') or 'needs someone now'}. Pick up and press 1 to take it."
        )
        try:
            await send_sms(db, person["phone"], heads_up)
        except Exception as exc:  # never let a text stop the ring
            log.warning("live_transfer.heads_up_error", error=str(exc))
    state.setdefault("attempts", []).append(
        {
            "name": person["name"],
            "phone": person["phone"],
            "at": datetime.now(UTC).isoformat(),
            "outcome": "ringing",
        }
    )
    save_transfer_state(conversation, state)
    await db.commit()
    log.info("live_transfer.ringing", conversation_id=str(conversation.id), step=step)
    return (
        f"<Dial timeout={quoteattr(str(RING_SECONDS))} callerId={quoteattr(caller_id)} "
        f'action={quoteattr(_url(conversation.id, "after", step))} method="POST">'
        f'<Number url={quoteattr(_url(conversation.id, "screen", step))} method="POST">'
        f"{escape(person['phone'])}</Number></Dial>"
    )


def _set_outcome(conversation: Conversation, step: int, outcome: str) -> None:
    """Record what happened on ring `step` (the step-th attempt)."""
    state = transfer_state(conversation)
    attempts = state.get("attempts") or []
    if step < len(attempts):
        attempts[step] = {**attempts[step], "outcome": outcome}
        state["attempts"] = attempts
        save_transfer_state(conversation, state)


@router.post("/{conversation_id}/start")
async def start(
    conversation_id: UUID, request: Request, db: AsyncSession = Depends(get_db)
) -> Response:
    """The caller's leg, just handed over by transfer_to_team: say we're connecting, ring person 1."""
    form = await _verified_form(request)
    conversation, business = await _load(db, conversation_id)
    # Twilio's "To" on the caller's leg is the business's Avansa line: the
    # number the team member sees (and saved from the contact card).
    ring = await _ring(db, conversation, business, 0, form.get("To", ""))
    return _twiml(f"<Say>{escape(_INTRO)}</Say>{ring}")


@router.post("/{conversation_id}/screen")
async def screen(
    conversation_id: UUID, request: Request, step: int = 0, db: AsyncSession = Depends(get_db)
) -> Response:
    """Played to the team member who picked up, before the caller is connected: who, why, press 1."""
    await _verified_form(request)
    conversation, business = await _load(db, conversation_id)
    who = await _customer_name(db, conversation) or "a caller"
    urgent = "an emergency" if conversation.escalation_trigger == "emergency" else "a caller"
    reason = transfer_state(conversation).get("reason") or "needs someone now"
    message = (
        f"Avansa call for {business.name}. {who} has {urgent}: {reason}. Press 1 to take the call."
        if urgent == "an emergency"
        else f"Avansa call for {business.name}. {who} would like to talk to someone: {reason}. "
        "Press 1 to take the call."
    )
    action = quoteattr(_url(conversation_id, "screen-result", step))
    return _twiml(
        f'<Gather numDigits="1" timeout={quoteattr(str(SCREEN_SECONDS))} action={action} method="POST">'
        f"<Say>{escape(message)}</Say></Gather><Hangup/>"
    )


@router.post("/{conversation_id}/screen-result")
async def screen_result(
    conversation_id: UUID, request: Request, step: int = 0, db: AsyncSession = Depends(get_db)
) -> Response:
    """Pressed 1: connect them and record who took it. Anything else: hang up their leg so the next person rings."""
    form = await _verified_form(request)
    conversation, _business = await _load(db, conversation_id)
    state = transfer_state(conversation)
    attempts = state.get("attempts") or []
    name = attempts[step]["name"] if step < len(attempts) else "the team"
    if form.get("Digits") != "1":
        _set_outcome(conversation, step, "declined")
        await db.commit()
        return _twiml("<Hangup/>")
    _set_outcome(conversation, step, "accepted")
    state = transfer_state(conversation)
    state["status"], state["connected_to"] = "connected", name
    save_transfer_state(conversation, state)
    # They have it now: the Inbox shows who, and nobody else gets alerted.
    conversation.escalation_claimed_by = name
    conversation.escalation_claimed_at = datetime.now(UTC)
    await db.commit()
    log.info("live_transfer.connected", conversation_id=str(conversation.id), step=step)
    return _twiml("")  # an empty response on the screening leg connects the call


@router.post("/{conversation_id}/after")
async def after(
    conversation_id: UUID, request: Request, step: int = 0, db: AsyncSession = Depends(get_db)
) -> Response:
    """Ring `step` ended. Connected: the conversation is over, hang up. Otherwise ring the next person (or fall back)."""
    form = await _verified_form(request)
    conversation, business = await _load(db, conversation_id)
    attempts = transfer_state(conversation).get("attempts") or []
    if step < len(attempts) and attempts[step].get("outcome") == "accepted":
        return _twiml("<Hangup/>")
    if step < len(attempts) and attempts[step].get("outcome") == "ringing":
        # Twilio's DialCallStatus: no-answer | busy | failed | canceled | completed
        # (completed here means they picked up but never pressed 1).
        dial_status = form.get("DialCallStatus", "no-answer")
        _set_outcome(conversation, step, "declined" if dial_status == "completed" else "no_answer")
    ring = await _ring(db, conversation, business, step + 1, form.get("To", ""))
    return _twiml(ring)
