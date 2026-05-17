"""Tests for lead agent tools."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.lead_tools import create_lead
from app.models import Business, Conversation, ServiceCatalogItem

pytestmark = pytest.mark.asyncio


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
