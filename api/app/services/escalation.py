"""Opening an escalation on a conversation and alerting the team, in one place.

Why one place: two tools can escalate. `handoff_to_human` does it for a
complaint, a request for a person, or an emergency; `create_lead` does it
when the job itself is an emergency. Both must follow the same rules, or an
emergency sends two alerts (docs/plans/escalation.md, "One alert per
emergency") and a customer calling back three times about one flood
triggers three rounds of alerts ("Duplicate calls").

The callers handle what's specific to them (linking a Customer, the reply
the agent gets back); this module owns the conversation's escalation fields
and the alert.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Business, Conversation
from app.services import business_hours, scheduler
from app.services.owner_notifications import ALL_CHANNELS, notify_owner

log = structlog.get_logger()

# Who decided this needed a human (stored on conversations.escalation_trigger):
# the customer asked, the agent judged it, or it's an emergency.
EscalationTrigger = Literal["customer_requested", "agent_judgment", "emergency"]

# What `open_escalation` did about the alert:
#   alerted          - first escalation for this customer; the team was alerted
#   repeat_caller    - the customer already had an open escalation on another
#                      conversation; the team got a short "called again" note
#   already_open     - this conversation was already escalated; nothing sent
#   silent           - flagged without an alert (a live transfer is ringing the
#                      team instead; alert_team_now runs if nobody answers)
AlertResult = Literal["alerted", "repeat_caller", "already_open", "silent"]


# Scheduled jobs (app.services.escalation_jobs). Re-alert everyone once if
# nobody has claimed the escalation this long after its texts went out.
REALERT_KIND = "escalation_realert"
REALERT_AFTER = timedelta(minutes=10)
# Send an after-hours escalation's held texts when the business opens.
HELD_ALERT_KIND = "escalation_held_alert"


@dataclass(frozen=True)
class EscalationOpened:
    """The outcome of `open_escalation`, for the caller's reply and logs."""

    alert: AlertResult
    # The other open escalation this one joined, when alert == "repeat_caller".
    earlier_conversation_id: str | None = None


def conversation_url(conversation: Conversation) -> str:
    """The dashboard link to one conversation, used in every alert so the owner lands on the transcript."""
    return f"{settings.frontend_base_url.rstrip('/')}/inbox/{conversation.id}"


def is_open(conversation: Conversation) -> bool:
    """True when the conversation is flagged for a human and nobody marked it handled yet."""
    return (
        conversation.escalation_status == "needs_review"
        and conversation.escalation_handled_at is None
    )


async def _earlier_open_escalation(
    db: AsyncSession, conversation: Conversation
) -> Conversation | None:
    """Another still-open escalation for the same customer at the same business, newest first.

    Matched by the linked Customer (deduped by phone number), so it works
    across the phone and web chat. A conversation without a customer can't
    be matched and returns None.
    """
    if conversation.customer_id is None:
        return None
    return await db.scalar(
        select(Conversation)
        .where(
            Conversation.business_id == conversation.business_id,
            Conversation.customer_id == conversation.customer_id,
            Conversation.id != conversation.id,
            Conversation.escalation_status == "needs_review",
            Conversation.escalation_handled_at.is_(None),
        )
        .order_by(Conversation.created_at.desc())
        .limit(1)
    )


def _alert_body(
    business: Business,
    trigger: EscalationTrigger,
    reason: str,
    customer_name: str | None,
    repeat: bool,
) -> str:
    """The text for a new escalation, before each person's "Take it" link is added.

    Plain ASCII only (see owner_notifications). No dashboard link: the claim
    page each person gets links there, and one URL keeps the text short.
    """
    # The model usually writes `reason` as a sentence ending in a period; drop
    # it so the template's own punctuation doesn't double up.
    reason_clause = reason.strip().rstrip(".")
    who = customer_name or ("The customer" if repeat else "A customer")
    if trigger == "emergency":
        if repeat:
            return (
                f"{business.name}: URGENT - {who} called again about their emergency - "
                f"{reason_clause}."
            )
        return (
            f"{business.name}: URGENT - {who} has an emergency - {reason_clause}. "
            "Call them as soon as you can."
        )
    if repeat:
        return f"{business.name}: {who} called again about their open request - {reason_clause}."
    return f"{business.name}: {who} needs a callback - {reason_clause}."


async def open_escalation(
    db: AsyncSession,
    business: Business,
    conversation: Conversation,
    *,
    trigger: EscalationTrigger,
    reason: str,
    customer_name: str | None,
    send_alert: bool = True,
) -> EscalationOpened:
    """Flag the conversation for a human and alert the team, at most once per open escalation.

    Link the conversation's Customer before calling this, so a repeat caller
    can be recognized.

    Steps:
      1. Already open on this conversation: change nothing, send nothing.
         The one exception is an upgrade to an emergency: the trigger and
         reason are updated and an urgent alert goes out, because "they
         now smell gas" is news the team must get.
      2. Otherwise flag it (`needs_review`, trigger, reason; a handled one
         reopens).
      3. If the same customer has another open escalation, send a short
         "called again" note instead of a full alert.
      4. Otherwise send the full alert.

    Args:
        db: The tool's session; the caller commits.
        business: The conversation's business.
        conversation: The conversation to flag.
        trigger: Who decided a human is needed, or "emergency".
        reason: What the team should call about, one line.
        customer_name: Shown in the alert; None falls back to "A customer".
        send_alert: False flags the conversation without alerting anyone or
            scheduling follow-ups. A live transfer uses it: it rings the team
            one by one instead, and calls alert_team_now if nobody answers.

    Returns:
        What happened about the alert. Never raises for a failed send:
        `notify_owner` records failures on the conversation instead.
    """
    upgraded_to_emergency = (
        is_open(conversation)
        and trigger == "emergency"
        and conversation.escalation_trigger != "emergency"
    )
    if is_open(conversation) and not upgraded_to_emergency:
        return EscalationOpened("already_open")

    conversation.escalation_status = "needs_review"
    conversation.escalation_trigger = trigger
    conversation.escalation_reason = reason
    # A fresh escalation is a new problem even if an earlier one on this
    # conversation was marked handled, so it always reopens.
    conversation.escalation_handled_at = None
    conversation.escalated_at = datetime.now(UTC)
    if not upgraded_to_emergency:
        # Whoever claimed an earlier, handled escalation hasn't claimed this one.
        conversation.escalation_claimed_by = None
        conversation.escalation_claimed_at = None
        conversation.escalation_claimed_via = None
    await db.flush()
    if not send_alert:
        return EscalationOpened("silent")

    earlier = None if upgraded_to_emergency else await _earlier_open_escalation(db, conversation)
    body = _alert_body(business, trigger, reason, customer_name, repeat=earlier is not None)
    now = datetime.now(UTC)
    # After hours, a non-emergency is emailed now and texted at opening (D2):
    # texting the crew at 10pm over a bill teaches them to mute alerts, and
    # then the 2am emergency is missed too. Emergencies always text now.
    hold_texts = trigger != "emergency" and not business_hours.is_open(business, now)
    await notify_owner(
        db,
        business,
        "escalation",
        body,
        conversation_id=str(conversation.id),
        claim_conversation=conversation,
        channels=frozenset({"email"}) if hold_texts else ALL_CHANNELS,
    )
    if earlier is None:
        # The earlier escalation already has its own follow-up scheduled.
        if hold_texts:
            await scheduler.schedule(
                db,
                HELD_ALERT_KIND,
                business_hours.next_opening(business, now),
                {"conversation_id": str(conversation.id), "body": body},
                business_id=business.id,
            )
        else:
            await scheduler.schedule(
                db,
                REALERT_KIND,
                now + REALERT_AFTER,
                {"conversation_id": str(conversation.id)},
                business_id=business.id,
            )
    if earlier is not None:
        log.info(
            "escalation.repeat_caller",
            conversation_id=str(conversation.id),
            earlier_conversation_id=str(earlier.id),
        )
        return EscalationOpened("repeat_caller", earlier_conversation_id=str(earlier.id))
    return EscalationOpened("alerted")


async def alert_team_now(
    db: AsyncSession,
    business: Business,
    conversation: Conversation,
    customer_name: str | None,
) -> None:
    """Alert everyone about this open escalation right now, and schedule its re-alert.

    For a live transfer nobody answered: the customer is waiting, so it
    texts immediately whatever the hours (no after-hours holding). Uses the
    conversation's own trigger and reason. The caller commits.
    """
    # The stored column is a plain string written only from EscalationTrigger.
    trigger = cast(EscalationTrigger, conversation.escalation_trigger or "customer_requested")
    body = _alert_body(
        business,
        trigger,
        conversation.escalation_reason or "wants to talk to someone",
        customer_name,
        repeat=False,
    )
    await notify_owner(
        db,
        business,
        "escalation",
        body,
        conversation_id=str(conversation.id),
        claim_conversation=conversation,
    )
    await scheduler.schedule(
        db,
        REALERT_KIND,
        datetime.now(UTC) + REALERT_AFTER,
        {"conversation_id": str(conversation.id)},
        business_id=business.id,
    )
