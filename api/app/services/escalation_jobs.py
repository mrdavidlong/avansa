"""Scheduled follow-ups for escalations: the held after-hours texts, one re-alert, and the live-transfer handover check.

Why: an alert nobody acts on is as bad as no alert. If nobody has claimed
an escalation 10 minutes after its texts went out, everyone gets one more
"still waiting" text. After hours, a non-emergency's texts wait for
opening time instead of going out at 10pm (docs/plans/escalation.md,
Phase 2; D2).

The handover check catches a live transfer that Vapi accepted but whose
caller never reached our bridge number (they hung up during the handover,
or the bridge leg didn't match): without it nobody would be texted.

All jobs re-check at run time, so nothing needs cancelling: an escalation
that was claimed or handled in the meantime just reports "skipped".
Registered with the scheduler by `register_jobs()`, called at startup.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.models import Business, Conversation, Customer
from app.services import scheduler
from app.services.escalation import (
    HELD_ALERT_KIND,
    REALERT_AFTER,
    REALERT_KIND,
    alert_team_now,
    is_open,
)
from app.services.live_transfer import (
    HANDOVER_CHECK_KIND,
    save_transfer_state,
    transfer_state,
)
from app.services.owner_notifications import notify_owner
from app.services.scheduler import DueTask, Outcome

log = structlog.get_logger()

# conversations.state_json key: when the last "still waiting" re-alert went
# out (ISO time). An escalation re-alerts at most once per REALERT_AFTER,
# even if an emergency upgrade scheduled a second re-alert.
REALERTED_AT_KEY = "escalation_realerted_at"


async def _load(session: AsyncSession, task: DueTask) -> tuple[Conversation, Business] | None:
    """The task's conversation and business, or None if either is gone or they don't match."""
    try:
        conversation_id = UUID(str(task.payload.get("conversation_id")))
    except ValueError:
        return None
    conversation = await session.get(Conversation, conversation_id)
    if conversation is None:
        return None
    business = await session.get(Business, conversation.business_id)
    if business is None or (task.business_id and business.id != task.business_id):
        return None
    return conversation, business


async def _customer_name(session: AsyncSession, conversation: Conversation) -> str | None:
    if conversation.customer_id is not None:
        customer = await session.get(Customer, conversation.customer_id)
        if customer is not None and customer.name:
            return customer.name
    return conversation.captured_name


async def send_realert(task: DueTask) -> Outcome:
    """Re-alert everyone, once, if the escalation is still open and nobody has claimed it."""
    async with AsyncSessionLocal() as session:
        loaded = await _load(session, task)
        if loaded is None:
            return Outcome("skipped", "conversation not found")
        conversation, business = loaded
        if not is_open(conversation):
            return Outcome("skipped", "escalation no longer open")
        if conversation.escalation_claimed_by:
            return Outcome("skipped", f"claimed by {conversation.escalation_claimed_by}")
        state = dict(conversation.state_json or {})
        last = state.get(REALERTED_AT_KEY)
        now = datetime.now(UTC)
        if last and now - datetime.fromisoformat(last) < REALERT_AFTER:
            return Outcome("skipped", "re-alerted recently")
        who = await _customer_name(session, conversation) or "a customer"
        reason = (conversation.escalation_reason or "").strip().rstrip(".")
        urgent = "URGENT - " if conversation.escalation_trigger == "emergency" else ""
        body = f"{business.name}: {urgent}Still waiting - nobody has taken {who}'s request yet - {reason}."
        state[REALERTED_AT_KEY] = now.isoformat()
        conversation.state_json = state
        await notify_owner(
            session,
            business,
            "escalation",
            body,
            conversation_id=str(conversation.id),
            claim_conversation=conversation,
        )
        await session.commit()
    return Outcome("done", "re-alert sent")


async def send_held_alert(task: DueTask) -> Outcome:
    """At opening time, text the after-hours escalation if it's still open and unclaimed, then schedule its re-alert."""
    async with AsyncSessionLocal() as session:
        loaded = await _load(session, task)
        if loaded is None:
            return Outcome("skipped", "conversation not found")
        conversation, business = loaded
        if not is_open(conversation):
            return Outcome("skipped", "escalation no longer open")
        if conversation.escalation_claimed_by:
            return Outcome("skipped", f"claimed by {conversation.escalation_claimed_by}")
        body = str(task.payload.get("body") or f"{business.name}: a customer needs a callback.")
        await notify_owner(
            session,
            business,
            "escalation",
            body,
            conversation_id=str(conversation.id),
            claim_conversation=conversation,
            channels=frozenset({"sms"}),
        )
        await scheduler.schedule(
            session,
            REALERT_KIND,
            datetime.now(UTC) + REALERT_AFTER,
            {"conversation_id": str(conversation.id)},
            business_id=business.id,
        )
        await session.commit()
    return Outcome("done", "held texts sent")


async def check_handover(task: DueTask) -> Outcome:
    """If a live transfer is still handing over (the caller never reached the bridge), alert everyone now."""
    async with AsyncSessionLocal() as session:
        loaded = await _load(session, task)
        if loaded is None:
            return Outcome("skipped", "conversation not found")
        conversation, business = loaded
        state = transfer_state(conversation)
        if state.get("status") != "handing_over":
            return Outcome("skipped", f"transfer {state.get('status') or 'gone'}")
        state["status"] = "handover_failed"
        save_transfer_state(conversation, state)
        await alert_team_now(
            session, business, conversation, await _customer_name(session, conversation)
        )
        await session.commit()
    log.warning("live_transfer.handover_never_arrived", conversation_id=str(conversation.id))
    return Outcome("done", "caller never reached the bridge: team alerted")


def register_jobs() -> None:
    """Register the handlers with the scheduler. Safe to call more than once.

    None is rerun_if_cut_off: all send texts, and a text sent twice is
    worse than a follow-up missed (the scheduler marks a cut-off one lost).
    """
    scheduler.register(REALERT_KIND, send_realert)
    scheduler.register(HELD_ALERT_KIND, send_held_alert)
    scheduler.register(HANDOVER_CHECK_KIND, check_handover)
