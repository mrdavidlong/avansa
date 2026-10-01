"""Tests for update_lead_intake's lead resolution and booking-mode guard.

Regression for eval finding F2: the tool used to load and update whatever
lead id the model passed, with no check that the lead belongs to the current
business. It now writes to the conversation's own lead when there is one, and
otherwise only to a lead of this business.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.lead_tools import update_lead_intake
from app.models import Business, Conversation, Customer, Lead, ToolLog

pytestmark = pytest.mark.asyncio


async def _seed_business_with_lead(
    db: AsyncSession, booking_mode: str = "calendar"
) -> tuple[Business, Lead]:
    """A business in ``booking_mode`` with one customer and one lead."""
    business = Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={"booking_mode": booking_mode},
    )
    db.add(business)
    await db.flush()
    customer = Customer(business_id=business.id, name="Pat", phone="5551111111")
    db.add(customer)
    await db.flush()
    lead = Lead(business_id=business.id, customer_id=customer.id, stage="new", intake_json={})
    db.add(lead)
    await db.flush()
    return business, lead


async def _seed_conversation(
    db: AsyncSession, business: Business, lead: Lead | None
) -> Conversation:
    """An open chat conversation, linked to ``lead`` when one is given."""
    conv = Conversation(
        business_id=business.id,
        channel="chat",
        status="open",
        lead_id=lead.id if lead else None,
    )
    db.add(conv)
    await db.flush()
    return conv


async def _invoke(
    db: AsyncSession, business: Business, conv: Conversation, lead_id: str, **kwargs
) -> str:
    """Run the tool with the ContextVars it reads (see test_lead_tools.py)."""
    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business.id))
    token_conv = current_conversation_id.set(str(conv.id))
    try:
        return await update_lead_intake.ainvoke({"lead_id": lead_id, **kwargs})
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)


@pytest.mark.parametrize(
    "lead_id_kind",
    ["own-lead", "malformed", "other-business-lead", "id-with-surrounding-text"],
)
async def test_conversation_lead_is_updated_whatever_id_the_model_passes(
    db: AsyncSession, lead_id_kind: str
) -> None:
    """With a lead on the conversation, that lead is updated — and another
    tenant's lead is never touched, even when its id is passed explicitly."""
    business, lead = await _seed_business_with_lead(db)
    _other_business, other_lead = await _seed_business_with_lead(db)
    conv = await _seed_conversation(db, business, lead)
    lead_id = {
        "own-lead": str(lead.id),
        "malformed": "lead-for-pat",
        "other-business-lead": str(other_lead.id),
        "id-with-surrounding-text": f"lead_id={lead.id}\ncustomer_name=Pat",
    }[lead_id_kind]

    result = await _invoke(db, business, conv, lead_id, intake_details={"symptom": "no heat"})

    assert "status=ok" in result
    await db.refresh(lead)
    await db.refresh(other_lead)
    assert lead.intake_json == {"symptom": "no heat"}
    assert other_lead.intake_json == {}


async def test_own_lead_id_works_without_a_conversation_lead(db: AsyncSession) -> None:
    """No lead on the conversation yet: a lead id of this business is used."""
    business, lead = await _seed_business_with_lead(db)
    conv = await _seed_conversation(db, business, None)

    result = await _invoke(db, business, conv, str(lead.id), intake_details={"age": 10})

    assert "status=ok" in result
    await db.refresh(lead)
    assert lead.intake_json == {"age": 10}


@pytest.mark.parametrize("lead_id_kind", ["other-business-lead", "malformed", "unknown-uuid"])
async def test_refuses_and_logs_without_a_matching_lead(
    db: AsyncSession, lead_id_kind: str
) -> None:
    """No conversation lead and no lead of this business matches: nothing is
    written anywhere, and the refusal leaves a tool_logs row."""
    business, _lead = await _seed_business_with_lead(db)
    _other_business, other_lead = await _seed_business_with_lead(db)
    conv = await _seed_conversation(db, business, None)
    lead_id = {
        "other-business-lead": str(other_lead.id),
        "malformed": "not-a-uuid",
        "unknown-uuid": str(uuid.uuid4()),
    }[lead_id_kind]

    result = await _invoke(db, business, conv, lead_id, intake_details={"symptom": "no heat"})

    assert result.startswith("Unable to update lead intake")
    await db.refresh(other_lead)
    assert other_lead.intake_json == {}
    logs = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "update_lead_intake")))
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].error


@pytest.mark.parametrize(
    ("booking_mode", "keeps_time"),
    [("none", False), ("preferred_time", True)],
)
async def test_preferred_time_in_intake_details_follows_booking_mode(
    db: AsyncSession, booking_mode: str, keeps_time: bool
) -> None:
    """Regression for eval finding F6: "none" mode must not store a time by
    this route either; other intake keys are still saved."""
    business, lead = await _seed_business_with_lead(db, booking_mode=booking_mode)
    conv = await _seed_conversation(db, business, lead)

    await _invoke(
        db,
        business,
        conv,
        str(lead.id),
        intake_details={"preferred_time": "next week", "symptom": "banging"},
    )

    await db.refresh(lead)
    assert lead.intake_json["symptom"] == "banging"
    assert ("preferred_time" in lead.intake_json) is keeps_time
