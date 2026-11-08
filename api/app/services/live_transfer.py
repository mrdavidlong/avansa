"""Live transfer: ring the team, one at a time, while the caller waits on the line.

Why: in an emergency (or when a caller asks for a person) a callback later
is the weak option if someone is free now (docs/plans/escalation.md,
Phase 3). The AI calls `transfer_to_team`, and from then on Avansa runs the
call itself on Twilio, not through Vapi's transfer:

  - Vapi's transfer on Twilio numbers has no ring timeout and ends the call
    when nobody answers. Running our own call script (TwiML) gives us a
    15-second ring per person, a fallback, and an audit trail.
  - Each ring stops at RING_SECONDS, before a carrier's ~20-25s
    no-answer forwarding: a tech whose cell forwards to the business line
    (which forwards to Avansa) would otherwise loop back into the AI.
  - Call screening: the person who picks up hears who's calling and why,
    and must press 1. Voicemail can't press 1, which is the reliable fix
    for voicemail detection (and it doubles as the "briefing").
  - Each person gets a heads-up text as their phone starts ringing.
  - If nobody presses 1, the caller hears that the team was alerted, and
    the whole alert list gets an urgent alert with claim links.

Progress is kept on the conversation (`state_json["live_transfer"]`): who
was rung, when, and what happened. It's the audit trail, shown in the Inbox.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import AlertRecipient, Business, Conversation, business_live_transfer
from app.services import business_hours
from app.services.alert_recipients import list_recipients, own_numbers

log = structlog.get_logger()

# How long each person's phone rings. Below carriers' ~20-25s no-answer
# forwarding, so a ring never forwards back into the AI (a transfer loop).
RING_SECONDS = 15
# How many people are rung at most, so the caller isn't on hold forever.
MAX_PEOPLE = 3
# Seconds the person who picked up has to press 1.
SCREEN_SECONDS = 8
# conversations.state_json key holding the transfer's progress (the audit trail).
TRANSFER_KEY = "live_transfer"
_TWILIO_API_BASE = "https://api.twilio.com/2010-04-01"


def transfer_allowed_now(business: Business, now: datetime | None = None) -> bool:
    """True when the business's setting allows a live transfer at `now`.

    "always": yes. "after_hours": only while the business is closed (during
    the day the caller already rang the office line before reaching the AI).
    "off": never.
    """
    mode = business_live_transfer(business)
    if mode == "always":
        return True
    if mode == "after_hours":
        return not business_hours.is_open(business, now or datetime.now(UTC))
    return False


async def people_to_ring(db: AsyncSession, business: Business) -> list[AlertRecipient]:
    """Who to ring, in list order: "takes live calls", a phone, never a business or Avansa line; at most MAX_PEOPLE."""
    blocked = own_numbers(business)
    people = [
        person
        for person in await list_recipients(db, business.id)
        if person.takes_live_calls and person.phone and person.phone not in blocked
    ]
    return people[:MAX_PEOPLE]


def start_url(conversation: Conversation) -> str | None:
    """Where Twilio fetches the transfer's call script; None without a public WEBHOOK_URL."""
    if not settings.webhook_url:
        return None
    return f"{settings.webhook_url.rstrip('/')}/api/v1/transfer/{conversation.id}/start"


async def redirect_call(call_sid: str, url: str) -> bool:
    """Point the live Twilio call at our call script. Returns False (logged) if Twilio refused or can't be reached.

    Once redirected, the call leaves Vapi: the AI is no longer on the line.
    """
    if not (settings.twilio_account_sid and settings.twilio_auth_token):
        log.warning("live_transfer.no_twilio_creds")
        return False
    endpoint = f"{_TWILIO_API_BASE}/Accounts/{settings.twilio_account_sid}/Calls/{call_sid}.json"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                endpoint,
                data={"Url": url, "Method": "POST"},
                auth=(settings.twilio_account_sid, settings.twilio_auth_token),
            )
    except Exception as exc:
        log.warning("live_transfer.redirect_error", error=str(exc))
        return False
    if resp.status_code >= 400:
        log.warning(
            "live_transfer.redirect_failed", status_code=resp.status_code, response=resp.text[:300]
        )
        return False
    return True


def transfer_state(conversation: Conversation) -> dict[str, Any]:
    """The transfer's progress as a deep copy, or {} when there is none.

    Deep on purpose: state_json is a plain JSON column, so SQLAlchemy only
    saves a change when the new value differs from the old one. Appending to
    a nested list of a shallow copy would change the old value too, and the
    update would be silently skipped.
    """
    return copy.deepcopy((conversation.state_json or {}).get(TRANSFER_KEY) or {})


def save_transfer_state(conversation: Conversation, state: dict[str, Any]) -> None:
    """Write the progress back. Reassigns state_json so SQLAlchemy sees the change."""
    whole = dict(conversation.state_json or {})
    whole[TRANSFER_KEY] = state
    conversation.state_json = whole


def new_transfer_state(people: list[AlertRecipient], reason: str) -> dict[str, Any]:
    """The starting record: who will be rung, in order, and why."""
    return {
        "started_at": datetime.now(UTC).isoformat(),
        "reason": reason,
        "people": [{"id": str(p.id), "name": p.name, "phone": p.phone} for p in people],
        # One entry per ring: {"name", "phone", "at", "outcome"}; outcome is
        # ringing | accepted | no_answer | declined (picked up, didn't press 1).
        "attempts": [],
        "status": "ringing",  # ringing | connected | nobody_answered
        "connected_to": None,
    }
