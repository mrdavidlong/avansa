"""Messaging and escalation tools for the agent runtime."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import structlog
from langchain_core.tools import tool

from app.agents.context import (
    TEXT_REPLY_SOURCES,
    current_business_id,
    current_conversation_id,
    current_source,
    db_session,
    serialize_session,
)
from app.agents.tools.lead_tools import clean_customer_name, find_or_create_customer
from app.agents.tools.phone import resolve_customer_phone
from app.agents.tools.tool_logger import write_tool_log
from app.core.config import settings
from app.models import Business, Conversation, Customer, Message, business_booking_link_url
from app.services.escalation import EscalationTrigger, open_escalation
from app.services.live_transfer import ACTIVE_STATUSES, transfer_state
from app.services.owner_notifications import notify_owner
from app.services.sms import send_sms
from app.services.takeover import AWAITING_KEY

log = structlog.get_logger()


@tool
@serialize_session
async def handoff_to_human(
    reason: str,
    trigger: EscalationTrigger,
    customer_name: str = "",
    customer_phone: str = "",
) -> str:
    """Escalate this conversation to a human team member.

    Use when:
    - The customer is upset about something you have already tried and failed
      to resolve — not merely because they expressed unhappiness.
    - The situation involves a complaint about past work.
    - The request is out of scope: something not in this business's service list.
    - The customer asks to speak to a person, or asks for a callback / to be
      contacted later — even if you already booked or handled everything else
      on this call. A request like "can someone call me back about this" is
      the phone equivalent of "let me speak to a person" and must call this
      tool, not just be answered in words ("sure, I'll have someone reach
      out") with nothing recorded.
    - You are uncertain and continuing could mislead the customer.
    - The customer confirmed an emergency from the Emergencies list in your
      instructions (after reading its safety instruction, if it has one).

    Do NOT escalate when the customer has only said they are unhappy, upset, or
    that something is wrong, without saying what. Ask what is going on first —
    most turn out to be ordinary service requests you can handle yourself.
    Escalating early costs the customer a day of waiting for something you
    could have booked in the same conversation.

    Args:
        reason: A brief description of why escalation is needed — specific
            enough that a human reading it later knows what to call about
            ("wants to dispute last month's invoice", not just "upset").
        trigger: "emergency" if the customer confirmed an emergency from
            your Emergencies list. "customer_requested" if the customer
            directly asked to speak to a person or asked for a callback.
            "agent_judgment" for every other case above (an unresolved
            complaint, a past-work dispute, an out-of-scope request, or your
            own uncertainty) — cases where you decided a human was needed, not
            the customer.
        customer_name: The customer's name, ONLY if you don't already have it
            on file for this conversation (e.g. create_lead hasn't already
            run). Ask once — "Can I get your name and best callback number so
            the team can reach you?" — before escalating. Never block the
            escalation if they decline or you don't get an answer; call this
            tool anyway without these fields. The return value tells you what
            to say next, which depends on whether a callback number ended up
            on file — never promise a follow-up on your own if it doesn't.
        customer_phone: The customer's best callback number, same rule as
            customer_name — only needed if not already on file, and never a
            reason to delay or skip the escalation.
    """
    db = db_session.get()
    business_id = current_business_id.get()

    # Best-effort: mark the conversation so it surfaces in the owner's Inbox.
    # The tool_logs row below is the durable audit record regardless of
    # whether this succeeds — current_conversation_id falls back to the raw
    # Vapi call_id (not a UUID) when conversation resolution failed upstream
    # (api/v1/vapi.py), and that must not stop the handoff from being logged.
    conversation_id_raw = current_conversation_id.get()
    try:
        conv = await db.get(Conversation, UUID(conversation_id_raw))
    except ValueError:
        conv = None
        log.warning(
            "agent.handoff_to_human.non_uuid_conversation_id",
            conversation_id=conversation_id_raw,
        )
    # A live transfer is already ringing the team (or connected them): a second
    # escalation would text everyone while their phones ring. The AI has been
    # seen calling both tools in one turn (real-call test, 2026-11-18).
    if conv is not None and transfer_state(conv).get("status") in ACTIVE_STATUSES:
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="handoff_to_human",
            input_data={"reason": reason, "trigger": trigger},
            output_data={"status": "transfer_in_progress"},
        )
        return (
            "The caller is already being put through to the team live, so this escalation "
            "was not needed and nothing more was sent. If you get to say anything, say only: "
            "'Connecting you now, please hold.'"
        )
    # Validate before anything reads it. An unusable value ("this number" with no
    # caller ID, a 9-digit mis-hearing) is treated as no number at all: the
    # escalation still goes through, and the "no callback number" path below
    # asks the customer for one. The raw value stays in the tool log.
    raw_customer_phone = customer_phone
    customer_phone = resolve_customer_phone(customer_phone) or ""

    # Whether anyone could actually call this customer back — either a number
    # just came in on this call, or one is already on file from earlier in
    # the conversation (e.g. create_lead already ran). Checked before the
    # linking below so it also covers the "already on file" case, where
    # customer_phone is correctly passed empty because the model was told
    # not to re-collect it.
    has_callback_number = bool(customer_phone)

    # An escalation that is still open (flagged, not yet marked handled) means
    # the team already has this conversation in its Inbox and the owner was
    # already alerted. Re-escalating — the model tends to on every "thanks" or
    # "bye" after a handoff — must not text the owner again.
    already_escalated = (
        conv is not None
        and conv.escalation_status == "needs_review"
        and conv.escalation_handled_at is None
    )
    # The one repeat that IS news: the first escalation had no way to reach the
    # customer and a number just arrived. The owner hears about that once.
    callback_number_added = (
        already_escalated and conv is not None and conv.customer_id is None and bool(customer_phone)
    )
    # The other repeat that IS news: an open escalation turns out to be an
    # emergency ("and now I smell gas"). It goes through as a new, urgent one.
    emergency_upgrade = (
        already_escalated
        and conv is not None
        and trigger == "emergency"
        and conv.escalation_trigger != "emergency"
    )
    if emergency_upgrade:
        status = "escalated"
    elif callback_number_added:
        status = "callback_number_added"
    elif already_escalated:
        status = "already_escalated"
    else:
        status = "escalated"

    await write_tool_log(
        db=db,
        business_id=business_id,
        tool_name="handoff_to_human",
        input_data={
            "reason": reason,
            "trigger": trigger,
            "customer_name": customer_name,
            "customer_phone": raw_customer_phone,
        },
        output_data={"status": status, "resolved_phone": customer_phone or None},
    )

    if conv is not None and already_escalated and not emergency_upgrade:
        if callback_number_added:
            customer = await find_or_create_customer(
                db, UUID(business_id), customer_name or None, customer_phone
            )
            conv.customer_id = customer.id
            await db.flush()
            business = await db.get(Business, UUID(business_id))
            if business is not None:
                conversation_link = f"{settings.frontend_base_url.rstrip('/')}/inbox/{conv.id}"
                await notify_owner(
                    db,
                    business,
                    "escalation",
                    f"{business.name}: {customer_name or 'The customer'} left a callback "
                    f"number for their earlier request. View: {conversation_link}",
                    conversation_id=conversation_id_raw,
                )
        elif conv.customer_id is None and customer_name and not conv.captured_name:
            # Same Inbox fallback as a first escalation: a name without a phone.
            conv.captured_name = customer_name
            await db.flush()
        elif conv.customer_id is not None and not has_callback_number:
            existing_customer = await db.get(Customer, conv.customer_id)
            has_callback_number = bool(existing_customer and existing_customer.phone)
    elif conv is not None:
        # Without this, an escalation on a conversation that never ran
        # create_lead has no name or phone anywhere — the Inbox shows
        # "Unknown customer" and there is nothing for the team to call back.
        # Only a Customer is linked here, not a Lead: an escalation isn't
        # necessarily a service request, so creating one would misrepresent
        # stage/service data for what might just be a complaint or question.
        # A phone alone is enough to link: it's the one field the team needs
        # to call back, and callers often answer "name and number?" with just
        # the number. Requiring both dropped that number from the dashboard.
        if conv.customer_id is None and customer_phone:
            customer = await find_or_create_customer(
                db, UUID(business_id), customer_name or None, customer_phone
            )
            conv.customer_id = customer.id
        elif conv.customer_id is None and customer_name:
            # Name but no phone: no Customer can be created (they're deduped by
            # phone), so keep the name on the conversation for the Inbox instead
            # of showing "Unknown customer".
            conv.captured_name = customer_name
        elif conv.customer_id is not None and not has_callback_number:
            existing_customer = await db.get(Customer, conv.customer_id)
            has_callback_number = bool(existing_customer and existing_customer.phone)
        await db.flush()

        business = await db.get(Business, UUID(business_id))
        if business is not None:
            # Flags the conversation and sends the one alert (or a short
            # "called again" note when this customer already has an open
            # escalation elsewhere). The Customer is linked above first so a
            # repeat caller can be recognized.
            opened = await open_escalation(
                db,
                business,
                conv,
                trigger=trigger,
                reason=reason,
                customer_name=customer_name or None,
            )
            log.info("agent.handoff_to_human.alert", alert=opened.alert)

    log.info(
        "agent.handoff_to_human",
        reason=reason,
        trigger=trigger,
        has_callback_number=has_callback_number,
        status=status,
    )
    if status == "already_escalated" and has_callback_number:
        return (
            "Already escalated earlier in this conversation — the team has it and "
            "the owner was already alerted, so nothing new was sent. Do not call "
            "handoff_to_human again in this conversation unless the customer raises "
            "a new problem. If the customer is just saying thanks or goodbye, reply "
            "briefly and warmly."
        )
    if has_callback_number and current_source.get() == "web_chat" and conv is not None:
        # Web chat: someone may be able to join the chat live (takeover,
        # Phase 2b). If nobody joins within a few minutes, the widget's next
        # check posts "the team will call you back" (app.services.takeover).
        state = dict(conv.state_json or {})
        state[AWAITING_KEY] = True
        conv.state_json = state
        await db.flush()
        urgent = "I've flagged this as urgent and " if trigger == "emergency" else "I've "
        return (
            "Escalation recorded. Tell the customer: "
            f"'{urgent}asked a team member to join this chat. If nobody can join in a few "
            "minutes, they'll call you back as soon as they can.' Do not promise a specific time."
        )
    if has_callback_number:
        # No time promise, ever (docs/plans/escalation.md, D4): the AI can't
        # know when someone will be free, and a broken promise costs more trust
        # than an honest "as soon as possible".
        if trigger == "emergency":
            return (
                "Escalation recorded as URGENT and the team was alerted. Tell the customer: "
                "'I've flagged this as urgent and alerted the team. Someone will call you back "
                "as soon as possible.' Do not promise a specific time."
            )
        return (
            "Escalation recorded. Tell the customer: "
            "'I've passed this to the team, and someone will follow up with you as soon as "
            "they can. Is there anything else I can note for them?' Do not promise a specific "
            "time or day."
        )
    # No callback number on file — a "someone will follow up" promise would be
    # a lie nobody can act on, so the instruction below tells the model not
    # to make it. Asking comes first: with the two options listed side by side,
    # gpt-4o told customers it had never asked "we can't reach you, call back"
    # (seen in the out_of_scope_handoff eval).
    return (
        "Escalation recorded, but there is no callback number on file for this "
        "customer yet, so nobody can follow up. Do NOT tell the customer someone "
        "will follow up. Your next reply must ask for their best callback number "
        "(and name, if you don't have it); once they give it, call handoff_to_human "
        "again with customer_phone so the team can reach them. Only if they have "
        "ALREADY declined or ignored that question earlier in this conversation, "
        "tell them plainly that without a number the team can't reach them and "
        "they're welcome to call back anytime."
    )


@tool
@serialize_session
async def send_booking_link(customer_phone: str = "") -> str:
    """Share the business's online booking link so the customer can schedule themselves.

    Use when the caller wants to book and this business handles its own
    scheduling (no live calendar to offer slots from). The link is delivered to
    fit the channel:
      - Web chat: the link is returned for you to paste straight into the chat —
        no phone number needed.
      - Phone call: the link is texted to the customer. Only call this AFTER the
        customer agrees to receive a text and you've confirmed the mobile number.

    Args:
        customer_phone: On a phone call, the mobile number to text. If omitted,
            the number already on file for this conversation is used. Ignored in
            web chat.
    """
    db = db_session.get()
    business_id = current_business_id.get()
    conversation_id = current_conversation_id.get()
    # Web chat and email show the link inline in the reply; voice channels text it.
    is_web_chat = current_source.get() in TEXT_REPLY_SOURCES

    business = await db.get(Business, UUID(business_id))
    booking_url = business_booking_link_url(business)

    # Defense in depth: refuse if the owner hasn't enabled + configured a booking
    # link, even if a stale Vapi assistant still exposes this tool (mirrors the
    # booking-tool guard in graph.run_vapi_tool_call).
    if booking_url is None:
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="send_booking_link",
            input_data={"customer_phone": customer_phone},
            output_data={"status": "disabled"},
        )
        return (
            "A self-booking link isn't enabled for this business. Capture the "
            "customer's preferred time with create_lead instead and let them know "
            "someone will follow up to confirm."
        )

    # Web chat: no SMS, no phone number — just hand the link back to share inline.
    if is_web_chat:
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="send_booking_link",
            input_data={"customer_phone": customer_phone},
            output_data={"status": "shared_in_chat", "url": booking_url},
        )
        log.info("agent.send_booking_link", business_id=business_id, status="shared_in_chat")
        return (
            "Share this booking link with the customer right here in the chat so they "
            f"can pick a time: {booking_url}"
        )

    # Resolve the destination: explicit arg wins, else the number on file.
    conv = await db.get(Conversation, UUID(conversation_id)) if conversation_id else None
    customer = await db.get(Customer, conv.customer_id) if conv and conv.customer_id else None
    # An explicit customer_phone is a one-off destination for THIS text only — it
    # never overwrites the number on file. When the caller's own number actually
    # changed, the agent calls update_customer_contact, which persists it; the
    # next send_booking_link with no arg then reads the corrected number from the
    # customer record.
    if (customer_phone or "").strip():
        to_number = resolve_customer_phone(customer_phone)
        if to_number is None:
            return (
                "That isn't a valid phone number, so no text was sent. Ask the "
                "customer for the mobile number to text (or offer the number "
                "they're calling from), then call this again."
            )
    else:
        to_number = (customer.phone if customer else "") or ""
    if not to_number:
        return (
            "I don't have a mobile number to text yet. Ask the customer for the "
            "best number to receive the booking link, then call this again."
        )

    # Records saved before placeholder names were filtered can still hold
    # "unknown"; greet without a name rather than "Hi unknown".
    greeting_name = clean_customer_name(customer.name) if customer else None
    name_part = f" {greeting_name}" if greeting_name else ""
    body = (
        f"Hi{name_part}, it's {business.name}. Book your appointment here: "
        f"{booking_url} Reply STOP to opt out."
    )

    # A customer-given number: test mode holds it back unless it is a team number.
    result = await send_sms(db, to_number, body, customer_of=business)

    await write_tool_log(
        db=db,
        business_id=business_id,
        tool_name="send_booking_link",
        input_data={"to": to_number, "body": body},
        output_data={"status": result.status, "sid": result.sid},
        error=result.error,
    )

    # Only status="sent" means the text actually went out. A no-op such as
    # skipped_no_creds (Twilio not configured) reports ok=True so call/chat flows
    # don't crash, but nothing was delivered — never let the agent confirm a text
    # that didn't send (trust P0, PRD §11). opted_out gets its own reply because
    # it's a standing decision, not a transient failure: retrying won't help, so
    # the agent must switch to another channel rather than offer to try again.
    if result.status == "opted_out":
        return (
            "This customer previously opted out of texts, so I can't text the "
            "link. Offer to read the booking details out, or take their preferred "
            "time instead."
        )
    if result.status != "sent":
        return (
            "I couldn't send the text just now. Offer to read out the booking link "
            "or take the customer's preferred time instead."
        )

    # Log the outbound text in the conversation thread so it shows in the Inbox.
    if conv:
        db.add(
            Message(
                conversation_id=conv.id,
                direction="out",
                sender_type="ai",
                body=body,
            )
        )
    # Record the consent basis for A2P compliance (caller agreed on a call they
    # initiated). Reassign the dict so SQLAlchemy detects the JSONB change.
    if customer is not None:
        prefs = dict(customer.preferences_json or {})
        prefs["sms_consent"] = {
            "granted_at": datetime.now(UTC).isoformat(),
            "basis": "verbal, inbound call",
        }
        customer.preferences_json = prefs
    await db.flush()

    log.info(
        "agent.send_booking_link",
        business_id=business_id,
        to=to_number,
        status=result.status,
    )
    return (
        "Booking link texted. Tell the customer: 'I've just texted you the booking "
        "link — you should see it in a few seconds. Anything else I can help with?'"
    )
