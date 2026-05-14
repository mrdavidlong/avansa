"""Tests for booking agent tools."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.booking_tools import create_booking
from app.models import Booking, Business, Conversation, Lead, Provider, ServiceCatalogItem

pytestmark = pytest.mark.asyncio


async def test_create_booking_uses_conversation_lead_when_argument_is_stale(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    current_lead_id = uuid.uuid4()
    stale_lead_id = uuid.uuid4()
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
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Mike Patterson",
            skills_json=[],
        )
    )
    db.add(
        Lead(
            id=stale_lead_id,
            business_id=business_id,
            stage="new",
            service_id=service_id,
        )
    )
    db.add(
        Lead(
            id=current_lead_id,
            business_id=business_id,
            stage="new",
            service_id=service_id,
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            lead_id=current_lead_id,
            channel="phone",
            status="open",
            external_thread_id="call_test",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await create_booking.ainvoke(
            {
                "lead_id": str(stale_lead_id),
                "provider_id": str(provider_id),
                "service_type": "Furnace Repair",
                "start_time": datetime(2026, 5, 14, 20, 0, tzinfo=timezone.utc).isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "Booking confirmed" in result

    booking = (await db.execute(select(Booking))).scalar_one()
    assert booking.lead_id == current_lead_id

    current_lead = await db.get(Lead, current_lead_id)
    stale_lead = await db.get(Lead, stale_lead_id)
    assert current_lead is not None
    assert stale_lead is not None
    assert current_lead.stage == "booked"
    assert stale_lead.stage == "new"
