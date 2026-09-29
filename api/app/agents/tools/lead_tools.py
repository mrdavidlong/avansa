"""Lead and customer management tools for the agent runtime."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import structlog
from langchain_core.tools import tool
from sqlalchemy import select

from app.agents.context import (
    current_business_id,
    current_conversation_id,
    current_source,
    db_session,
    serialize_session,
)
from app.agents.tools.tool_logger import write_tool_log
from app.models import (
    Business,
    Conversation,
    Customer,
    Lead,
    ServiceCatalogItem,
    business_booking_mode,
)
from app.services.owner_notifications import notify_owner

log = structlog.get_logger()


async def _find_or_create_customer(
    db: Any, business_id: Any, name: str | None, phone: str
) -> Customer:
    """Find a customer by (business_id, phone) or create one.

    `name` may be None (a caller who gave only a number); an existing record's
    name is never overwritten with a missing one.

    Customers are deduped per-business by phone number — the same shape used
    by create_lead, update_lead_change_request, and handoff_to_human, so a
    returning customer keeps one record no matter which tool first captured
    them. Backfills the name onto an existing record if it changed.
    """
    existing = await db.execute(
        select(Customer).where(
            Customer.business_id == business_id,
            Customer.phone == phone,
        )
    )
    customer = existing.scalar_one_or_none()

    if customer is None:
        customer = Customer(business_id=business_id, name=name, phone=phone)
        db.add(customer)
        await db.flush()
        await db.refresh(customer)
        log.info(
            "db.customer.insert",
            business_id=str(business_id),
            customer_id=str(customer.id),
            name=customer.name,
            phone=customer.phone,
            source=current_source.get(),
        )
    elif name and customer.name != name:
        old_name = customer.name
        customer.name = name
        log.info(
            "db.customer.update",
            business_id=str(business_id),
            customer_id=str(customer.id),
            old_name=old_name,
            name=customer.name,
            phone=customer.phone,
            source=current_source.get(),
        )
    else:
        log.info(
            "db.customer.reuse",
            business_id=str(business_id),
            customer_id=str(customer.id),
            name=customer.name,
            phone=customer.phone,
            source=current_source.get(),
        )
    return customer


def _backfill_customer_address(customer: Customer, address: str) -> bool:
    """Persist a collected address onto a customer only when none is on file.

    Customers are deduped per-business (matched by phone), so a returning
    customer keeps one record across leads/conversations. Address is set when
    that record is first inserted; this helper fills it in afterwards if it was
    missing. Fill-only-when-empty is deliberate: the agent may later supply a
    partial value (e.g. a bare zip for service-area confirmation), and we must
    never clobber a full address already on record.

    Returns True if it mutated the customer.
    """
    if address and not customer.address:
        customer.address = address
        return True
    return False


@tool
@serialize_session
async def create_lead(
    customer_name: str,
    customer_phone: str,
    service_type: str,
    urgency: str = "normal",
    address: str = "",
    preferred_time: str = "",
) -> str:
    """Create a lead record when a customer has expressed interest in a service.

    Call this after collecting the customer's name, phone number, and the service
    they need. Also links the lead to the current conversation.

    Args:
        customer_name: Full name of the customer.
        customer_phone: Customer's phone number (any format).
        service_type: The type of service requested (e.g. "AC Repair", "Furnace Tune-Up").
        urgency: "emergency" if the situation is urgent (no heat/cooling, gas smell), else "normal".
        address: Customer's address or zip code for service area confirmation.
        preferred_time: Customer's preferred day and time window in their own words
            (e.g. "Tuesday afternoon", "next Friday morning"). Only set this in
            lead-capture mode where booking is disabled and the business will
            follow up to confirm scheduling.

    Returns:
        A confirmation message with the lead ID, or an error description.
    """
    from uuid import UUID

    db = db_session.get()
    business_id = current_business_id.get()
    conversation_id = current_conversation_id.get()

    inputs = {
        "customer_name": customer_name,
        "customer_phone": customer_phone,
        "service_type": service_type,
        "urgency": urgency,
        "address": address,
        "preferred_time": preferred_time,
    }

    try:
        biz_uuid = UUID(business_id)

        # Guard: if this conversation already has a lead, reuse it instead of
        # creating a duplicate. Agents sometimes call create_lead twice during
        # a single session (e.g. after clarifying details). When the customer
        # supplies a new/changed value on the re-call (most importantly a revised
        # preferred_time in lead-capture mode), patch it onto the existing lead so
        # the change is persisted — otherwise the new value is silently dropped.
        if conversation_id:
            conv = await db.get(Conversation, UUID(conversation_id))
            if conv and conv.lead_id:
                existing = await db.get(Lead, conv.lead_id)
                if existing:
                    patched = {**(existing.intake_json or {})}
                    changed: list[str] = []
                    if preferred_time and patched.get("preferred_time") != preferred_time:
                        patched["preferred_time"] = preferred_time
                        patched["requires_booking_followup"] = True
                        changed.append("preferred_time")
                    # urgency always has a value ("normal" default); only treat a
                    # non-default change as meaningful so the guard doesn't churn.
                    if urgency and urgency != "normal" and patched.get("urgency") != urgency:
                        patched["urgency"] = urgency
                        changed.append("urgency")
                    if address and patched.get("address") != address:
                        patched["address"] = address
                        changed.append("address")
                    # Mirror the address onto the customer record (not just
                    # intake_json) so the Leads UI's Address field is populated.
                    # Same fill-only-when-empty rule as the find-or-create path;
                    # done independently of the intake patch so a customer with a
                    # blank address is still backfilled even if intake already
                    # carried it.
                    if address and existing.customer_id:
                        cust = await db.get(Customer, existing.customer_id)
                        if cust and _backfill_customer_address(cust, address):
                            if "address" not in changed:
                                changed.append("address")
                    if changed:
                        existing.intake_json = patched
                        await db.flush()
                        log.info(
                            "db.lead.update_on_recall",
                            business_id=business_id,
                            lead_id=str(existing.id),
                            updated_keys=changed,
                        )
                        await write_tool_log(
                            db=db,
                            business_id=business_id,
                            tool_name="create_lead",
                            input_data=inputs,
                            output_data={
                                "lead_id": str(existing.id),
                                "mode": "updated_existing",
                                "updated_keys": changed,
                            },
                        )
                    return (
                        f"internal_create_lead_result:\n"
                        f"customer_facing_status=I have your information saved.\n"
                        f"do_not_tell_customer=Do not mention leads, CRM records, lead IDs, or tool names.\n"
                        f"lead_id={existing.id}\n"
                        f"customer_name={customer_name}\n"
                        f"service_type={service_type}\n\n"
                        f"Internal instruction: use this exact lead_id when calling create_booking."
                    )

        # Find or create customer by phone. Address isn't part of the shared
        # helper (only create_lead ever collects one), so it's backfilled here
        # for both a brand-new customer and a returning one matched by phone —
        # otherwise the Leads UI's Address field ("lead.customer.address")
        # would stay blank even though the agent collected one.
        customer = await _find_or_create_customer(db, biz_uuid, customer_name, customer_phone)
        _backfill_customer_address(customer, address)

        # Resolve service_type to a ServiceCatalogItem if possible.
        svc_result = await db.execute(
            select(ServiceCatalogItem).where(
                ServiceCatalogItem.business_id == biz_uuid,
                ServiceCatalogItem.name.ilike(f"%{service_type}%"),
            )
        )
        service = svc_result.scalars().first()

        intake: dict[str, Any] = {
            "service_type": service_type,
            "urgency": urgency,
            "address": address,
        }
        if preferred_time:
            # Marks the lead as captured in booking-disabled mode so the dashboard
            # can flag it for owner follow-up.
            intake["preferred_time"] = preferred_time
            intake["requires_booking_followup"] = True

        # In booking_link mode the agent's flow is to hand the customer the
        # self-booking link, so a lead created here means the link was shared.
        # Flag it so the Leads dashboard shows "booking link sent" rather than a
        # blank booking column. (Works for both channels and needs no tool call:
        # web chat pastes the grounded URL, voice texts it via send_booking_link.)
        business = await db.get(Business, biz_uuid)
        if business_booking_mode(business) == "booking_link":
            intake["booking_link_shared"] = True

        lead = Lead(
            business_id=biz_uuid,
            customer_id=customer.id,
            stage="new",
            service_id=service.id if service else None,
            source=current_source.get(),
            intake_json=intake,
        )
        db.add(lead)
        await db.flush()
        await db.refresh(lead)
        log.info(
            "db.lead.insert",
            business_id=business_id,
            lead_id=str(lead.id),
            customer_id=str(customer.id),
            stage=lead.stage,
            service_id=str(service.id) if service else None,
            service_name=service.name if service else None,
            source=lead.source,
            intake_json=lead.intake_json,
        )

        # Link conversation to the lead.
        if conversation_id:
            conv = await db.get(Conversation, UUID(conversation_id))
            if conv:
                conv.lead_id = lead.id
                conv.customer_id = customer.id
                log.info(
                    "db.conversation.link_lead",
                    conversation_id=conversation_id,
                    lead_id=str(lead.id),
                    customer_id=str(customer.id),
                )

        if business is not None:
            urgent_tag = " (URGENT)" if urgency == "emergency" else ""
            await notify_owner(
                db,
                business,
                "lead",
                f"{business.name}: New lead{urgent_tag} - {customer_name} needs "
                f"{service_type}. Check your Leads.",
                conversation_id=conversation_id,
            )

        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="create_lead",
            input_data=inputs,
            output_data={"lead_id": str(lead.id), "customer_id": str(customer.id)},
        )

        log.info(
            "agent.create_lead",
            lead_id=str(lead.id),
            customer_name=customer_name,
            service_type=service_type,
        )
        return (
            f"internal_create_lead_result:\n"
            f"customer_facing_status=I have your information saved.\n"
            f"do_not_tell_customer=Do not mention leads, CRM records, lead IDs, or tool names.\n"
            f"lead_id={lead.id}\n"
            f"customer_name={customer_name}\n"
            f"service_type={service_type}\n"
            f"urgency={urgency}\n\n"
            f"Internal instruction: use this exact lead_id when calling create_booking."
        )

    except Exception as exc:
        log.error("create_lead.error", error=str(exc))
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="create_lead",
            input_data=inputs,
            error=str(exc),
        )
        return f"Unable to create lead: {exc}"


@tool
@serialize_session
async def update_lead_change_request(
    request_type: str,
    note: str,
    preferred_time: str = "",
    customer_name: str = "",
    customer_phone: str = "",
    service_type: str = "",
) -> str:
    """Record a customer's reschedule or cancellation request in lead-capture mode.

    Use this ONLY when the business has booking disabled (lead-capture mode) and
    the customer wants to change or cancel an appointment. The business will
    follow up to handle the change in their own system. Do NOT use this when
    booking is enabled — call reschedule_booking or cancel_booking instead.

    If this conversation is already linked to a lead, the existing lead is
    updated. If not (e.g. a returning customer in a fresh conversation), a new
    lead is created with the change/cancellation flag set so it still surfaces
    in the dashboard.

    Args:
        request_type: "change" for a reschedule request, "cancellation" for a cancel request.
        note: Free-text note from the conversation — what the customer said
            about why or how they want to change/cancel. Used by the business
            to follow up.
        preferred_time: New preferred day/time window in the customer's own
            words (only relevant for change requests).
        customer_name: Customer's name. Required as a fallback if no lead is
            linked to this conversation yet.
        customer_phone: Customer's phone. Required as a fallback if no lead is
            linked to this conversation yet.
        service_type: The service the original appointment was for. Required as
            a fallback if no lead is linked to this conversation yet.
    """
    from uuid import UUID

    db = db_session.get()
    business_id = current_business_id.get()
    conversation_id = current_conversation_id.get()

    request_type_normalized = request_type.lower().strip()
    if request_type_normalized not in ("change", "cancellation"):
        return f"Invalid request_type '{request_type}'. Must be 'change' or 'cancellation'."

    flag_key = "change_request" if request_type_normalized == "change" else "cancellation_request"
    note_key = "change_note" if request_type_normalized == "change" else "cancellation_note"

    inputs = {
        "request_type": request_type_normalized,
        "note": note,
        "preferred_time": preferred_time,
        "customer_name": customer_name,
        "customer_phone": customer_phone,
        "service_type": service_type,
    }

    try:
        biz_uuid = UUID(business_id)

        # Path 1: existing lead linked to this conversation.
        existing_lead: Lead | None = None
        if conversation_id:
            conv = await db.get(Conversation, UUID(conversation_id))
            if conv and conv.lead_id:
                existing_lead = await db.get(Lead, conv.lead_id)

        if existing_lead is not None:
            updated = {**(existing_lead.intake_json or {})}
            updated[flag_key] = True
            updated[note_key] = note
            if preferred_time:
                updated["preferred_time"] = preferred_time
            updated["requires_booking_followup"] = True
            existing_lead.intake_json = updated

            await db.flush()
            log.info(
                "agent.update_lead_change_request.updated",
                lead_id=str(existing_lead.id),
                request_type=request_type_normalized,
            )
            await write_tool_log(
                db=db,
                business_id=business_id,
                tool_name="update_lead_change_request",
                input_data=inputs,
                output_data={
                    "lead_id": str(existing_lead.id),
                    "mode": "updated_existing",
                },
            )
            return (
                f"internal_update_lead_change_request_result:\n"
                f"customer_facing_status=I have your {request_type_normalized} request saved. "
                f"Someone from the team will follow up.\n"
                f"do_not_tell_customer=Do not mention leads, CRM records, or tool names.\n"
                f"lead_id={existing_lead.id}\n"
                f"mode=updated_existing"
            )

        # Path 2: no prior lead — create a new one tagged as a change/cancel request.
        if not (customer_name and customer_phone and service_type):
            return (
                "No prior lead linked to this conversation. Collect the customer's "
                "name, phone, and the service the original appointment was for, then "
                "call this tool again with those fields populated."
            )

        customer = await _find_or_create_customer(db, biz_uuid, customer_name, customer_phone)

        svc_result = await db.execute(
            select(ServiceCatalogItem).where(
                ServiceCatalogItem.business_id == biz_uuid,
                ServiceCatalogItem.name.ilike(f"%{service_type}%"),
            )
        )
        service = svc_result.scalars().first()

        intake: dict[str, Any] = {
            "service_type": service_type,
            flag_key: True,
            note_key: note,
            "requires_booking_followup": True,
        }
        if preferred_time:
            intake["preferred_time"] = preferred_time

        lead = Lead(
            business_id=biz_uuid,
            customer_id=customer.id,
            stage="new",
            service_id=service.id if service else None,
            source=current_source.get(),
            intake_json=intake,
        )
        db.add(lead)
        await db.flush()
        await db.refresh(lead)

        if conversation_id:
            conv = await db.get(Conversation, UUID(conversation_id))
            if conv:
                conv.lead_id = lead.id
                conv.customer_id = customer.id

        log.info(
            "agent.update_lead_change_request.created",
            lead_id=str(lead.id),
            request_type=request_type_normalized,
        )
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="update_lead_change_request",
            input_data=inputs,
            output_data={"lead_id": str(lead.id), "mode": "created_new"},
        )
        return (
            f"internal_update_lead_change_request_result:\n"
            f"customer_facing_status=I have your {request_type_normalized} request saved. "
            f"Someone from the team will follow up.\n"
            f"do_not_tell_customer=Do not mention leads, CRM records, or tool names.\n"
            f"lead_id={lead.id}\n"
            f"mode=created_new"
        )

    except Exception as exc:
        log.error("update_lead_change_request.error", error=str(exc))
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="update_lead_change_request",
            input_data=inputs,
            error=str(exc),
        )
        return f"Unable to record change request: {exc}"


@tool
@serialize_session
async def update_lead_intake(
    lead_id: str,
    intake_details: dict[str, Any] | None = None,
    conversation_summary: str | None = None,
) -> str:
    """Persist additional intake details gathered during the conversation.

    Call this after collecting specifics like equipment age, symptom description,
    or warranty status. Also provide a conversation_summary at the end of the
    intake phase to capture what was discussed.

    Only include fields the customer actually provided — do not infer or assume
    values for questions that weren't answered. It's fine to call with only
    a conversation_summary if no new structured fields were gathered.

    Args:
        lead_id: UUID string returned by create_lead.
        intake_details: Key-value pairs of details gathered, e.g.
            {"furnace_age_years": 10, "symptom": "no heat"}.
            Only include keys for answers the customer actually gave.
            Omit if you only want to update the summary.
        conversation_summary: Plain-English summary of the conversation,
            including the problem description, relevant details, and any
            follow-up context for the technician.
    """
    from uuid import UUID

    db = db_session.get()
    business_id = current_business_id.get()

    intake_details = intake_details or {}

    inputs = {
        "lead_id": lead_id,
        "intake_details": intake_details,
        "conversation_summary": conversation_summary,
    }

    try:
        lead = await db.get(Lead, UUID(lead_id))
        if lead is None:
            return f"Lead {lead_id} not found."

        updated_intake = {**lead.intake_json, **intake_details}
        lead.intake_json = updated_intake

        if conversation_summary:
            lead.conversation_summary = conversation_summary
            # Stamp so the freshness check in ensure_lead_summary won't
            # regenerate over a still-fresh agent-supplied summary.
            lead.conversation_summary_updated_at = datetime.now(UTC)

        await db.flush()

        log.info(
            "agent.update_lead_intake",
            lead_id=lead_id,
            added_keys=list(intake_details.keys()),
            has_summary=bool(conversation_summary),
        )
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="update_lead_intake",
            input_data=inputs,
            output_data={"lead_id": lead_id, "updated_keys": list(intake_details.keys())},
        )
        return f"internal_update_lead_intake_result:\nstatus=ok\nlead_id={lead_id}\ndo_not_tell_customer=Do not mention this update to the customer."

    except Exception as exc:
        log.error("update_lead_intake.error", error=str(exc))
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="update_lead_intake",
            input_data=inputs,
            error=str(exc),
        )
        return f"Unable to update lead intake: {exc}"


@tool
@serialize_session
async def update_customer_contact(
    phone: str = "",
    name: str = "",
    email: str = "",
) -> str:
    """Update the customer's contact info on file when they tell you it changed.

    Use this when the caller corrects or updates their OWN contact details — most
    commonly "my number changed" — so future follow-ups (texts, callbacks) reach
    them at the right place. Persists to the customer record for this conversation.

    Do NOT use this when the customer simply wants a one-off message (e.g. a
    booking link) sent to a different number — for that, pass the number straight
    to send_booking_link instead and leave their contact on file unchanged.

    Only pass the fields the customer actually gave; omit the rest.

    Args:
        phone: The customer's new phone number, in their own words/format.
        name: Corrected name, if they updated it.
        email: Corrected email, if they updated it.
    """
    from uuid import UUID

    db = db_session.get()
    business_id = current_business_id.get()
    conversation_id = current_conversation_id.get()

    inputs = {"phone": phone, "name": name, "email": email}

    conv = await db.get(Conversation, UUID(conversation_id)) if conversation_id else None
    customer = await db.get(Customer, conv.customer_id) if conv and conv.customer_id else None
    if customer is None:
        # No customer record yet — capture the lead first so there's something to update.
        return (
            "I don't have the customer on file yet. Collect their name, phone, and "
            "service with create_lead first, then update contact details if they change."
        )

    changed: list[str] = []
    new_phone = phone.strip()
    if new_phone and new_phone != (customer.phone or ""):
        customer.phone = new_phone
        changed.append("phone")
    new_name = name.strip()
    if new_name and new_name != (customer.name or ""):
        customer.name = new_name
        changed.append("name")
    new_email = email.strip()
    if new_email and new_email != (customer.email or ""):
        customer.email = new_email
        changed.append("email")

    if not changed:
        return "internal_update_customer_contact_result:\nstatus=noop (nothing changed)"

    await db.flush()

    log.info("agent.update_customer_contact", business_id=business_id, changed=changed)
    await write_tool_log(
        db=db,
        business_id=business_id,
        tool_name="update_customer_contact",
        input_data=inputs,
        output_data={"changed": changed},
    )
    return (
        f"internal_update_customer_contact_result:\nstatus=ok\nupdated={','.join(changed)}\n"
        "Tell the customer you've updated their details."
    )
