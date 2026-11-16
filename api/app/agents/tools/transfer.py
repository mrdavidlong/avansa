"""The live-transfer tool: put a phone caller through to the team (docs/plans/escalation.md, Phase 3)."""

from __future__ import annotations

from uuid import UUID

import structlog
from langchain_core.tools import tool

from app.agents.context import (
    TEXT_REPLY_SOURCES,
    current_business_id,
    current_call_sid,
    current_caller_number,
    current_conversation_id,
    current_source,
    db_session,
    serialize_session,
)
from app.agents.tools.lead_tools import find_or_create_customer
from app.agents.tools.phone import resolve_customer_phone
from app.agents.tools.tool_logger import write_tool_log
from app.models import Business, Conversation, Customer
from app.services.escalation import EscalationTrigger, alert_team_now, open_escalation
from app.services.live_transfer import (
    new_transfer_state,
    people_to_ring,
    redirect_call,
    save_transfer_state,
    start_url,
    transfer_allowed_now,
)

log = structlog.get_logger()

# What the agent is told when a live transfer can't happen, so it falls back
# to the ordinary escalation instead of promising a connection.
_NOT_AVAILABLE = (
    "A live transfer isn't available right now. Do not tell the caller you're connecting "
    "them. Call handoff_to_human instead, with the same reason and trigger."
)


@tool
@serialize_session
async def transfer_to_team(
    reason: str,
    trigger: EscalationTrigger,
    customer_name: str = "",
    customer_phone: str = "",
) -> str:
    """Put the caller through to someone on the team, live, on this phone call.

    Use instead of handoff_to_human, on a phone call, when the caller confirmed
    an emergency from your Emergencies list, or asked to speak to a person. Read
    any safety instruction first, and get the caller's name and callback number
    first (in case nobody answers). The team's phones are rung one at a time;
    if nobody picks up, the caller is told the team was alerted. If this tool
    says a transfer isn't available, call handoff_to_human instead.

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
    call_sid = current_call_sid.get()
    try:
        conversation = await db.get(Conversation, UUID(current_conversation_id.get()))
    except ValueError:
        conversation = None
    if business is None or conversation is None or not call_sid:
        return await _done("no_call", _NOT_AVAILABLE)
    if not transfer_allowed_now(business):
        return await _done("not_enabled_now", _NOT_AVAILABLE)
    people = await people_to_ring(db, business)
    url = start_url(conversation)
    if not people or url is None:
        return await _done("nobody_to_ring", _NOT_AVAILABLE)

    # Who to call back if nobody answers: the number they gave, else caller ID.
    phone = resolve_customer_phone(customer_phone) or resolve_customer_phone(
        current_caller_number.get() or ""
    )
    if conversation.customer_id is None and phone:
        customer = await find_or_create_customer(db, business.id, customer_name or None, phone)
        conversation.customer_id = customer.id
    name = customer_name or None
    if name is None and conversation.customer_id is not None:
        existing = await db.get(Customer, conversation.customer_id)
        name = existing.name if existing else None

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
    save_transfer_state(conversation, new_transfer_state(people, reason))
    # Commit before redirecting: Twilio fetches the call script right away,
    # in another request that must already see this transfer.
    await db.commit()

    if not await redirect_call(call_sid, url):
        # The call couldn't be handed over; the caller is still with the AI.
        await alert_team_now(db, business, conversation, name)
        await db.commit()
        return await _done(
            "redirect_failed",
            "The transfer couldn't be started, so the team was sent an urgent alert instead. "
            "Tell the caller: 'I couldn't put you through just now, but I've sent an urgent "
            "alert to the team and someone will call you back as soon as possible.' Do not "
            "promise a specific time.",
        )
    return await _done(
        "transferring",
        "The call is now being put through to the team; you're leaving the call. "
        "If you get to say anything, say only: 'Connecting you now, please hold.'",
    )
