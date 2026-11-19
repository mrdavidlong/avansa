"""The live-transfer tool: put a phone caller through to the team (docs/plans/escalation.md, Phase 3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from langchain_core.tools import tool

from app.agents.context import (
    TEXT_REPLY_SOURCES,
    current_business_id,
    current_caller_number,
    current_control_url,
    current_conversation_id,
    current_source,
    db_session,
    serialize_session,
)
from app.agents.tools.lead_tools import clean_customer_name, find_or_create_customer
from app.agents.tools.phone import resolve_customer_phone
from app.agents.tools.tool_logger import write_tool_log
from app.core.config import settings
from app.models import Business, Conversation, Customer
from app.services import scheduler
from app.services.escalation import EscalationTrigger, alert_team_now, open_escalation
from app.services.live_transfer import (
    ACTIVE_STATUSES,
    HANDOVER_CHECK_KIND,
    HANDOVER_SECONDS,
    bridge_number,
    hand_call_to_bridge,
    new_transfer_state,
    people_to_ring,
    save_transfer_state,
    transfer_allowed_now,
    transfer_state,
)

log = structlog.get_logger()

# What the agent is told when a live transfer can't happen, so it falls back
# to the ordinary escalation instead of promising a connection.
_NOT_AVAILABLE = (
    "A live transfer isn't available right now. Do not tell the caller you're connecting "
    "them. Call handoff_to_human instead, with the same reason and trigger."
)
# What the agent is told if it tries a second escalation mid-transfer.
_ALREADY_TRANSFERRING = (
    "The caller is already being put through to the team. Do not call handoff_to_human "
    "or this tool again. If you get to say anything, say only: 'Connecting you now, "
    "please hold.'"
)
# conversations.state_json key: True once the tool has sent the AI back to ask
# for a missing name or callback number. Asked once only, so a caller who
# won't say is still put through on the next try.
_ASKED_KEY = "live_transfer_asked_details"


@tool
@serialize_session
async def transfer_to_team(
    reason: str,
    trigger: EscalationTrigger,
    customer_name: str = "",
    customer_phone: str = "",
) -> str:
    """Put the caller through to someone on the team, live, on this phone call.

    Use instead of handoff_to_human (never both), on a phone call, when the
    caller confirmed an emergency from your Emergencies list, or asked to speak
    to a person. Read any safety instruction first, and get the caller's name
    and callback number first (in case nobody answers). The team's phones are
    rung one at a time; if nobody picks up, the caller is told the team was
    alerted. If this tool says a transfer isn't available, call
    handoff_to_human instead.

    Args:
        reason: What the team should know when they answer, a few words
            ("burst pipe flooding the kitchen").
        trigger: "emergency" for a confirmed emergency; "customer_requested"
            when the caller asked for a person.
        customer_name: The caller's name, if not already on file.
        customer_phone: The caller's callback number, if not already on file.
    """
    db = db_session.get()
    business_id = current_business_id.get()
    log_input = {
        "reason": reason,
        "trigger": trigger,
        "customer_name": customer_name,
        "customer_phone": customer_phone,
    }

    async def _done(status: str, message: str) -> str:
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="transfer_to_team",
            input_data=log_input,
            output_data={"status": status},
        )
        log.info("agent.transfer_to_team", status=status)
        return message

    if current_source.get() in TEXT_REPLY_SOURCES:
        return await _done("not_a_phone_call", _NOT_AVAILABLE)
    business = await db.get(Business, UUID(business_id))
    control_url = current_control_url.get()
    try:
        conversation = await db.get(Conversation, UUID(current_conversation_id.get()))
    except ValueError:
        conversation = None
    if business is None or conversation is None or not control_url:
        return await _done("no_call", _NOT_AVAILABLE)
    if not transfer_allowed_now(business, trigger):
        return await _done("not_enabled_now", _NOT_AVAILABLE)
    people = await people_to_ring(db, business)
    bridge = bridge_number()
    if not people or bridge is None or not settings.webhook_url:
        return await _done("nobody_to_ring", _NOT_AVAILABLE)
    if transfer_state(conversation).get("status") in ACTIVE_STATUSES:
        return await _done("already_transferring", _ALREADY_TRANSFERRING)

    # Who to call back if nobody answers: the number they gave, else caller ID,
    # else what's on file. Placeholders ("unknown") count as nothing given.
    existing = (
        await db.get(Customer, conversation.customer_id) if conversation.customer_id else None
    )
    name = clean_customer_name(customer_name) or (existing.name if existing else None)
    phone = (
        resolve_customer_phone(customer_phone)
        or resolve_customer_phone(current_caller_number.get() or "")
        or (existing.phone if existing else None)
    )
    if (name is None or phone is None) and not (conversation.state_json or {}).get(_ASKED_KEY):
        # The team needs both if nobody picks up: send the AI back to ask, once.
        conversation.state_json = {**(conversation.state_json or {}), _ASKED_KEY: True}
        await db.commit()
        missing = " and ".join(
            what for what, value in (("name", name), ("callback number", phone)) if value is None
        )
        return await _done(
            "asked_for_details",
            f"Before transferring, ask the caller for their {missing}, in case the line drops "
            "and the team needs to call back. Then call transfer_to_team again with what they "
            "said. If they won't say, call transfer_to_team again anyway. Do not call "
            "handoff_to_human.",
        )
    if conversation.customer_id is None and phone:
        customer = await find_or_create_customer(db, business.id, name, phone)
        conversation.customer_id = customer.id

    # Flag it now (Needs Human in the Inbox), but don't alert the whole list
    # while their phones are about to ring one by one.
    await open_escalation(
        db,
        business,
        conversation,
        trigger=trigger,
        reason=reason,
        customer_name=name,
        send_alert=False,
    )
    save_transfer_state(
        conversation, new_transfer_state(people, reason, current_caller_number.get())
    )
    # If the caller never reaches the bridge (hung up mid-handover), this
    # alerts everyone; saved with the transfer, so one never exists without
    # the other.
    await scheduler.schedule(
        db,
        HANDOVER_CHECK_KIND,
        datetime.now(UTC) + timedelta(seconds=HANDOVER_SECONDS),
        {"conversation_id": str(conversation.id)},
        business_id=business.id,
    )
    # Commit before handing over: the bridge leg arrives in another request
    # that must already see this transfer.
    await db.commit()

    if not await hand_call_to_bridge(control_url, bridge):
        # The call couldn't be handed over; the caller is still with the AI.
        state = transfer_state(conversation)
        state["status"] = "handover_failed"
        save_transfer_state(conversation, state)
        await alert_team_now(db, business, conversation, name)
        await db.commit()
        return await _done(
            "handover_failed",
            "The transfer couldn't be started, so the team was sent an urgent alert instead. "
            "Tell the caller: 'I couldn't put you through just now, but I've sent an urgent "
            "alert to the team and someone will call you back as soon as possible.' Do not "
            "promise a specific time, and do not call handoff_to_human: the team has it.",
        )
    return await _done(
        "transferring",
        "The call is now being put through to the team; you're leaving the call. "
        "If you get to say anything, say only: 'Connecting you now, please hold.' "
        "Do not call handoff_to_human: the team already has it.",
    )
