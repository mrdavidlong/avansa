"""Tests for lead agent tools."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.lead_tools import create_lead
from app.models import Business, Conversation, Customer, Lead, ServiceCatalogItem

pytestmark = pytest.mark.asyncio


async def _create_lead_for_mode(db: AsyncSession, booking_mode: str) -> Lead:
    """Run create_lead against a fresh business in the given booking mode and
    return the resulting Lead so tests can inspect its intake_json."""
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json={"booking_mode": booking_mode},
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        await create_lead.ainvoke(
            {
                "customer_name": "Ivan",
                "customer_phone": "2068760987",
                "service_type": "Furnace Repair",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    conv = await db.get(Conversation, conversation_id)
    return await db.get(Lead, conv.lead_id)


async def test_create_lead_flags_booking_link_shared_in_booking_link_mode(
    db: AsyncSession,
) -> None:
    """booking_link mode hands the customer the self-booking link, so the lead
    is flagged so the Leads dashboard can show "booking link sent"."""
    lead = await _create_lead_for_mode(db, "booking_link")
    assert lead.intake_json.get("booking_link_shared") is True


async def test_create_lead_does_not_flag_booking_link_shared_in_other_modes(
    db: AsyncSession,
) -> None:
    """Non-booking_link modes must not get the flag (it'd mislabel the column)."""
    lead = await _create_lead_for_mode(db, "none")
    assert "booking_link_shared" not in lead.intake_json


async def test_create_lead_result_marks_internal_terms_as_not_customer_facing(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await create_lead.ainvoke(
            {
                "customer_name": "Ivan",
                "customer_phone": "2068760987",
                "service_type": "Furnace Repair",
                "urgency": "emergency",
                "address": "123 R St",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "internal_create_lead_result:" in result
    assert "customer_facing_status=I have your information saved." in result
    assert "Do not mention leads, CRM records, lead IDs, or tool names." in result
    assert "lead_id=" in result
    assert "Internal instruction: use this exact lead_id" in result


async def test_create_lead_recall_updates_preferred_time_on_existing_lead(
    db: AsyncSession,
) -> None:
    """In preferred_time mode the agent re-calls create_lead when the customer
    changes their preferred window. The dedup guard must patch the new value
    onto the existing lead rather than silently dropping it."""
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json={"booking_mode": "preferred_time"},
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        # First call creates the lead with the original preferred time.
        await create_lead.ainvoke(
            {
                "customer_name": "Ava",
                "customer_phone": "2068760987",
                "service_type": "Furnace Repair",
                "preferred_time": "Friday afternoon",
            }
        )
        conv = await db.get(Conversation, conversation_id)
        first_lead_id = conv.lead_id

        # Customer changes their mind: re-call with a new preferred_time.
        await create_lead.ainvoke(
            {
                "customer_name": "Ava",
                "customer_phone": "2068760987",
                "service_type": "Furnace Repair",
                "preferred_time": "Friday morning",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    conv = await db.get(Conversation, conversation_id)
    # No duplicate lead, and the preferred time was actually updated.
    assert conv.lead_id == first_lead_id
    lead = await db.get(Lead, conv.lead_id)
    await db.refresh(lead)
    assert lead.intake_json.get("preferred_time") == "Friday morning"
    assert lead.intake_json.get("requires_booking_followup") is True


async def test_create_lead_backfills_address_on_returning_customer(
    db: AsyncSession,
) -> None:
    """A returning customer (matched by phone) who has no address on file but
    supplies one during a new lead must get it persisted to their customer
    record — otherwise the Leads UI shows a blank Address even though the agent
    collected it."""
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    # Pre-existing customer with no address on file.
    existing = Customer(
        business_id=business_id,
        name="Adam",
        phone="+12068760987",  # stored numbers are E.164
        address=None,
    )
    db.add(existing)
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        await create_lead.ainvoke(
            {
                "customer_name": "Adam",
                "customer_phone": "2068760987",
                "service_type": "Furnace Repair",
                "address": "742 Evergreen Terrace",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    # Same customer was reused (no duplicate), now with the address persisted.
    customers = (
        (
            await db.execute(
                select(Customer).where(Customer.business_id == business_id)
            )
        )
        .scalars()
        .all()
    )
    assert len(customers) == 1
    await db.refresh(customers[0])
    assert customers[0].address == "742 Evergreen Terrace"


async def test_create_lead_recall_backfills_address_on_existing_lead(
    db: AsyncSession,
) -> None:
    """When the agent re-calls create_lead in the SAME conversation and supplies
    an address it didn't have the first time, the dedup guard must mirror it onto
    the customer record (not just intake_json) so the Leads UI's Address field is
    populated."""
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        # First call: no address yet — creates the lead and customer.
        await create_lead.ainvoke(
            {
                "customer_name": "Adam",
                "customer_phone": "2068760987",
                "service_type": "Furnace Repair",
            }
        )
        conv = await db.get(Conversation, conversation_id)
        first_lead_id = conv.lead_id

        # Second call in the same conversation: customer now gives an address.
        await create_lead.ainvoke(
            {
                "customer_name": "Adam",
                "customer_phone": "2068760987",
                "service_type": "Furnace Repair",
                "address": "742 Evergreen Terrace",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    # No duplicate lead, and the address is mirrored onto the single customer.
    conv = await db.get(Conversation, conversation_id)
    assert conv.lead_id == first_lead_id
    customers = (
        (
            await db.execute(
                select(Customer).where(Customer.business_id == business_id)
            )
        )
        .scalars()
        .all()
    )
    assert len(customers) == 1
    await db.refresh(customers[0])
    assert customers[0].address == "742 Evergreen Terrace"
