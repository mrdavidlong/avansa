"""Lead and customer management tools for the agent runtime."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import structlog
from langchain_core.tools import tool
from sqlalchemy import select

from app.agents.context import current_business_id, current_conversation_id, current_source, db_session
from app.agents.tools.tool_logger import write_tool_log
from app.models import Conversation, Customer, Lead, ServiceCatalogItem

log = structlog.get_logger()


@tool
async def create_lead(
    customer_name: str,
    customer_phone: str,
    service_type: str,
    urgency: str = "normal",
    address: str = "",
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
    }

    try:
        biz_uuid = UUID(business_id)

        # Guard: if this conversation already has a lead, return it instead of
        # creating a duplicate. Agents sometimes call create_lead twice during
        # a single session (e.g. after clarifying details).
        if conversation_id:
            conv = await db.get(Conversation, UUID(conversation_id))
            if conv and conv.lead_id:
                existing = await db.get(Lead, conv.lead_id)
                if existing:
                    return (
                        f"internal_create_lead_result:\n"
                        f"customer_facing_status=I have your information saved.\n"
                        f"do_not_tell_customer=Do not mention leads, CRM records, lead IDs, or tool names.\n"
                        f"lead_id={existing.id}\n"
                        f"customer_name={customer_name}\n"
                        f"service_type={service_type}\n\n"
                        f"Internal instruction: use this exact lead_id when calling create_booking."
                    )

        # Find or create customer by phone.
        existing_customer = await db.execute(
            select(Customer).where(
                Customer.business_id == biz_uuid,
                Customer.phone == customer_phone,
            )
        )
        customer = existing_customer.scalar_one_or_none()

        if customer is None:
            customer = Customer(
                business_id=biz_uuid,
                name=customer_name,
                phone=customer_phone,
                address=address or None,
            )
            db.add(customer)
            await db.flush()
            await db.refresh(customer)
            log.info(
                "db.customer.insert",
                business_id=business_id,
                customer_id=str(customer.id),
                name=customer.name,
                phone=customer.phone,
                address=customer.address,
                source=current_source.get(),
            )
        elif customer.name != customer_name and customer_name:
            old_name = customer.name
            customer.name = customer_name
            log.info(
                "db.customer.update",
                business_id=business_id,
                customer_id=str(customer.id),
                old_name=old_name,
                name=customer.name,
                phone=customer.phone,
                address=customer.address,
                source=current_source.get(),
            )
        else:
            log.info(
                "db.customer.reuse",
                business_id=business_id,
                customer_id=str(customer.id),
                name=customer.name,
                phone=customer.phone,
                address=customer.address,
                source=current_source.get(),
            )

        # Resolve service_type to a ServiceCatalogItem if possible.
        svc_result = await db.execute(
            select(ServiceCatalogItem).where(
                ServiceCatalogItem.business_id == biz_uuid,
                ServiceCatalogItem.name.ilike(f"%{service_type}%"),
            )
        )
        service = svc_result.scalars().first()

        lead = Lead(
            business_id=biz_uuid,
            customer_id=customer.id,
            stage="new",
            service_id=service.id if service else None,
            source=current_source.get(),
            intake_json={
                "service_type": service_type,
                "urgency": urgency,
                "address": address,
            },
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
async def update_lead_intake(
    lead_id: str,
    intake_details: dict[str, Any],
    conversation_summary: str | None = None,
) -> str:
    """Persist additional intake details gathered during the conversation.

    Call this after collecting specifics like equipment age, symptom description,
    or warranty status. Also provide a conversation_summary at the end of the
    intake phase to capture what was discussed.

    Only include fields the customer actually provided — do not infer or assume
    values for questions that weren't answered.

    Args:
        lead_id: UUID string returned by create_lead.
        intake_details: Key-value pairs of details gathered, e.g.
            {"furnace_age_years": 10, "symptom": "no heat"}.
            Only include keys for answers the customer actually gave.
        conversation_summary: Plain-English summary of the conversation,
            including the problem description, relevant details, and any
            follow-up context for the technician.
    """
    from uuid import UUID

    db = db_session.get()
    business_id = current_business_id.get()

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
            lead.conversation_summary_updated_at = datetime.now(timezone.utc)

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
