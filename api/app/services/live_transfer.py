"""Live transfer: ring the team, one at a time, while the caller waits on the line.

Why: in an emergency (or when a caller asks for a person) a callback later
is the weak option if someone is free now (docs/plans/escalation.md,
Phase 3). The AI calls `transfer_to_team`, and from then on Avansa runs the
call itself on Twilio:

  - The handover: Vapi transfers the caller to our "bridge" number
    (LIVE_TRANSFER_BRIDGE_NUMBER), whose voice webhook is our call script.
    It has to be Vapi's own transfer (through the call's live-control URL):
    when we redirected the call ourselves on Twilio, Vapi saw its audio
    stream stop and hung the call up within a second (real-call test,
    2026-11-18). Vapi's transfer to a person directly is no good either: on
    Twilio numbers it has no ring timeout and ends the call when nobody
    answers. Our script answers the bridge leg at once, so neither applies.
  - Running our own call script (TwiML) gives us a 15-second ring per
    person, a fallback, and an audit trail.
  - Each ring stops at RING_SECONDS, before a carrier's ~20-25s
    no-answer forwarding: a tech whose cell forwards to the business line
    (which forwards to Avansa) would otherwise loop back into the AI.
  - Call screening: the person who picks up hears who's calling and why,
    and must press 1. Voicemail can't press 1, which is the reliable fix
    for voicemail detection (and it doubles as the "briefing").
  - Each person gets a heads-up text once their phone is actually ringing
    (Twilio's "ringing" status callback), naming the number to answer.
  - If nobody presses 1, the caller hears that the team was alerted, and
    the whole alert list gets an urgent alert with claim links.

Progress is kept on the conversation (`state_json["live_transfer"]`): who
was rung, when, and what happened. It's the audit trail, shown in the Inbox.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import (
    AlertRecipient,
    Business,
    Conversation,
    business_live_transfer,
    business_live_transfer_person,
)
from app.services import business_hours
from app.services.alert_recipients import list_recipients, own_numbers
from app.services.sms import normalize_e164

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
# How long after transfer_to_team the bridge leg may arrive and still be
# matched to its conversation. Vapi's transfer takes a few seconds; anything
# much older is a stale handover that must not capture an unrelated call.
HANDOVER_SECONDS = 120
# Scheduler job (app.services.escalation_jobs.check_handover), due
# HANDOVER_SECONDS after a handover: alerts everyone if the caller never
# reached the bridge number.
HANDOVER_CHECK_KIND = "live_transfer_handover_check"
# Transfer statuses during which the AI must not escalate again (the team's
# phones are ringing, or someone already has the caller).
ACTIVE_STATUSES = frozenset({"handing_over", "ringing", "connected"})


def transfer_allowed_now(business: Business, trigger: str, now: datetime | None = None) -> bool:
    """True when the business's setting for this kind of call allows a live transfer at `now`.

    An emergency follows `live_transfer`; a caller asking for a person (any
    other trigger) follows `live_transfer_person`. For either: "always": yes.
    "after_hours": only while the business is closed. "off": never.

    Args:
        business: The business taking the call.
        trigger: The escalation trigger, "emergency" or "customer_requested".
        now: The moment to check (UTC); defaults to now.
    """
    mode = (
        business_live_transfer(business)
        if trigger == "emergency"
        else business_live_transfer_person(business)
    )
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


def bridge_number() -> str | None:
    """The number Vapi transfers callers to, whose webhook runs our call script; None when not set up."""
    return normalize_e164(settings.live_transfer_bridge_number or "")


def ai_line(business: Business) -> str | None:
    """The business's Avansa number: the caller ID the team sees when their phone rings.

    It's the number they saved from the contact card, so a transfer is
    recognizable, and the number the heads-up text tells them to answer.
    """
    return normalize_e164(str((business.settings_json or {}).get("vapi_phone_number") or ""))


async def hand_call_to_bridge(control_url: str, bridge: str) -> bool:
    """Ask Vapi to transfer the live call to the bridge number. Returns False (logged) if Vapi refused or can't be reached.

    Uses Vapi's live call control (`call.monitor.controlUrl`, on by default,
    no auth unless the assistant turns it on). Once Vapi transfers, the AI is
    off the call and Twilio fetches our call script for the bridge leg.

    Args:
        control_url: The call's live-control URL from the Vapi tool-call webhook.
        bridge: The bridge number, E.164.
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                control_url,
                json={"type": "transfer", "destination": {"type": "number", "number": bridge}},
            )
    except Exception as exc:
        log.warning("live_transfer.handover_error", error=str(exc))
        return False
    if resp.status_code >= 400:
        log.warning(
            "live_transfer.handover_failed", status_code=resp.status_code, response=resp.text[:300]
        )
        return False
    return True


async def find_handover(db: AsyncSession, from_number: str) -> Conversation | None:
    """The conversation whose caller just arrived on the bridge number, or None.

    Vapi's transfer keeps the caller's own number as caller ID, so the bridge
    leg's From is matched against the caller number saved when the transfer
    began. When Vapi shows the business's Avansa line instead, that matches
    too. Only transfers still handing over, from the last HANDOVER_SECONDS,
    count; the newest wins.

    Args:
        db: Active session.
        from_number: Twilio's From on the bridge leg.
    """
    caller = normalize_e164(from_number)
    if caller is None:
        return None
    since = datetime.now(UTC) - timedelta(seconds=HANDOVER_SECONDS)
    # Cheap prefilter on plain columns (a transfer that began in the window
    # was saved in it); the transfer's own status and start time decide.
    rows = await db.scalars(
        select(Conversation)
        .where(Conversation.channel == "phone", Conversation.updated_at >= since)
        .order_by(Conversation.updated_at.desc())
    )
    for conversation in rows.all():
        state = transfer_state(conversation)
        if state.get("status") != "handing_over":
            continue
        if datetime.fromisoformat(state["started_at"]) < since:
            continue
        if caller == state.get("caller_number"):
            return conversation
        business = await db.get(Business, conversation.business_id)
        if business is not None and caller == ai_line(business):
            return conversation
    return None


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


def new_transfer_state(
    people: list[AlertRecipient], reason: str, caller_number: str | None
) -> dict[str, Any]:
    """The starting record: who will be rung, in order, why, and the caller's number (to match the bridge leg)."""
    return {
        "started_at": datetime.now(UTC).isoformat(),
        "reason": reason,
        "caller_number": normalize_e164(caller_number or ""),
        "people": [{"id": str(p.id), "name": p.name, "phone": p.phone} for p in people],
        # One entry per ring: {"name", "phone", "at", "outcome", "texted"};
        # outcome is ringing | accepted | no_answer | declined (picked up,
        # didn't press 1); texted is True once the heads-up went out.
        "attempts": [],
        # handing_over (Vapi is transferring to the bridge) | ringing |
        # connected | nobody_answered | handover_failed (Vapi refused)
        "status": "handing_over",
        "connected_to": None,
    }
