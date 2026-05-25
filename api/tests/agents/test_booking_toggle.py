"""Tests for the booking_enabled toggle.

Covers:
  - default_business_settings() defaults to OFF (lead-capture mode).
  - business_booking_enabled() preserves legacy ON behavior for rows that
    pre-date the toggle (i.e. missing the key).
  - get_tools() filters the tool set based on the flag.
  - create_lead with preferred_time flags the lead as requiring follow-up.
  - update_lead_change_request updates an existing lead OR creates a new
    one (fallback) when no lead is linked to the conversation.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import (
    current_business_id,
    current_conversation_id,
    db_session,
)
from app.agents.tools import get_tools
from app.agents.tools.lead_tools import create_lead, update_lead_change_request
from app.models import (
    Business,
    Conversation,
    Lead,
    ServiceCatalogItem,
    business_booking_enabled,
    default_business_settings,
)

# ── default + helper (sync) ─────────────────────────────────────


def test_default_business_settings_disables_booking() -> None:
    settings = default_business_settings()
    assert settings["booking_enabled"] is False, (
        "New businesses should default to lead-capture-only mode; owners opt "
        "into booking explicitly from the Availability tab."
    )


def test_business_booking_enabled_defaults_true_for_legacy_rows() -> None:
    # Row that pre-dates the toggle — key is missing. Helper must return True
    # so existing pilots keep working with the legacy booking flow.
    business = Business(
        name="Legacy HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={"hours": {}},
    )
    assert business_booking_enabled(business) is True


def test_business_booking_enabled_respects_explicit_false() -> None:
    business = Business(
        name="Lead-capture HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={"hours": {}, "booking_enabled": False},
    )
    assert business_booking_enabled(business) is False


def test_business_booking_enabled_handles_none() -> None:
    assert business_booking_enabled(None) is True


# ── get_tools ────────────────────────────────────────────────────


def test_get_tools_with_booking_on_includes_booking_tools() -> None:
    tools = get_tools(booking_enabled=True)
    names = {t.name for t in tools}
    assert "get_availability" in names
    assert "create_booking" in names
    assert "reschedule_booking" in names
    assert "cancel_booking" in names
    assert "update_lead_change_request" not in names


def test_get_tools_with_booking_off_excludes_booking_tools() -> None:
    tools = get_tools(booking_enabled=False)
    names = {t.name for t in tools}
    assert "get_availability" not in names
    assert "create_booking" not in names
    assert "reschedule_booking" not in names
    assert "cancel_booking" not in names
    # Lead-capture-mode tool must be present so the agent can record
    # reschedule/cancel intent onto a lead.
    assert "update_lead_change_request" in names


def test_get_tools_always_includes_base_tools() -> None:
    for flag in (True, False):
        names = {t.name for t in get_tools(booking_enabled=flag)}
        assert "search_knowledge" in names
        assert "create_lead" in names
        assert "update_lead_intake" in names
        assert "handoff_to_human" in names


# ── async tests below need a DB ──────────────────────────────────

pytestmark = pytest.mark.asyncio


# ── create_lead preferred_time path ──────────────────────────────


async def _seed_minimal_business(
    db: AsyncSession, business_id: uuid.UUID, conversation_id: uuid.UUID
) -> None:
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


async def test_create_lead_with_preferred_time_flags_followup(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    await _seed_minimal_business(db, business_id, conversation_id)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await create_lead.ainvoke(
            {
                "customer_name": "Pat",
                "customer_phone": "5551111111",
                "service_type": "Furnace Repair",
                "urgency": "normal",
                "address": "1 Main St",
                "preferred_time": "Tuesday afternoon",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "lead_id=" in result

    leads = (await db.execute(select(Lead))).scalars().all()
    assert len(leads) == 1
    intake = leads[0].intake_json
    assert intake["preferred_time"] == "Tuesday afternoon"
    assert intake["requires_booking_followup"] is True


async def test_create_lead_without_preferred_time_does_not_flag(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    await _seed_minimal_business(db, business_id, conversation_id)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        await create_lead.ainvoke(
            {
                "customer_name": "Sam",
                "customer_phone": "5552222222",
                "service_type": "Furnace Repair",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    leads = (await db.execute(select(Lead))).scalars().all()
    assert len(leads) == 1
    intake = leads[0].intake_json
    assert "preferred_time" not in intake
    assert "requires_booking_followup" not in intake


# ── update_lead_change_request ───────────────────────────────────


async def test_update_lead_change_request_updates_existing_lead(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    await _seed_minimal_business(db, business_id, conversation_id)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        # Step 1: existing lead from earlier in the conversation.
        await create_lead.ainvoke(
            {
                "customer_name": "Jordan",
                "customer_phone": "5553333333",
                "service_type": "Furnace Repair",
                "preferred_time": "Wednesday morning",
            }
        )

        # Step 2: customer asks to reschedule — should update the same lead.
        result = await update_lead_change_request.ainvoke(
            {
                "request_type": "change",
                "note": "Wants to move to Thursday afternoon instead.",
                "preferred_time": "Thursday afternoon",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "mode=updated_existing" in result

    leads = (await db.execute(select(Lead))).scalars().all()
    assert len(leads) == 1, "Reschedule must NOT create a duplicate lead."
    intake = leads[0].intake_json
    assert intake["change_request"] is True
    assert intake["preferred_time"] == "Thursday afternoon"
    assert intake["requires_booking_followup"] is True
    assert intake["change_note"].startswith("Wants to move")


async def test_update_lead_change_request_creates_new_lead_when_no_prior(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    await _seed_minimal_business(db, business_id, conversation_id)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await update_lead_change_request.ainvoke(
            {
                "request_type": "cancellation",
                "note": "Can't make the appointment, moving cities.",
                "customer_name": "Alex",
                "customer_phone": "5554444444",
                "service_type": "Furnace Repair",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "mode=created_new" in result

    leads = (await db.execute(select(Lead))).scalars().all()
    assert len(leads) == 1
    intake = leads[0].intake_json
    assert intake["cancellation_request"] is True
    assert intake["requires_booking_followup"] is True
    assert "cancellation_note" in intake


async def test_update_lead_change_request_rejects_bad_request_type(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    await _seed_minimal_business(db, business_id, conversation_id)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await update_lead_change_request.ainvoke(
            {
                "request_type": "reschedule",  # invalid — must be "change"
                "note": "anything",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "Invalid request_type" in result
