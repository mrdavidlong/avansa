"""Tests for the booking_mode model + tool gating.

Covers:
  - default_business_settings() defaults to "none" (no booking).
  - business_booking_mode() reads the explicit mode and falls back to "none".
  - business_booking_enabled() is True only in calendar mode.
  - get_tools() filters the tool set based on the mode.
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
    current_caller_number,
    current_conversation_id,
    db_session,
)
from app.agents.tools import get_tools
from app.agents.tools.lead_tools import create_lead, update_lead_change_request
from app.models import (
    Business,
    Conversation,
    Lead,
    Message,
    ServiceCatalogItem,
    business_booking_enabled,
    business_booking_mode,
    default_business_settings,
)

# ── default + helper (sync) ─────────────────────────────────────


def _biz(**settings_json) -> Business:
    return Business(
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json=settings_json,
    )


def test_default_business_settings_is_none_mode() -> None:
    settings = default_business_settings()
    assert settings["booking_mode"] == "none", (
        "New businesses should default to no booking; owners opt into a richer "
        "mode explicitly from the Appointment Booking tab."
    )
    # The legacy boolean must be gone — booking_mode is the only source of truth.
    assert "booking_enabled" not in settings


def test_business_booking_mode_reads_explicit_value() -> None:
    for mode in ("none", "preferred_time", "booking_link", "calendar"):
        assert business_booking_mode(_biz(booking_mode=mode)) == mode


def test_business_booking_mode_defaults_to_none() -> None:
    # Row missing the key, an unknown value, and a null business all fall back
    # to the conservative "none" — an unidentifiable business must not book.
    assert business_booking_mode(_biz(hours={})) == "none"
    assert business_booking_mode(_biz(booking_mode="bogus")) == "none"
    assert business_booking_mode(None) == "none"


def test_business_booking_enabled_true_only_for_calendar() -> None:
    assert business_booking_enabled(_biz(booking_mode="calendar")) is True
    for mode in ("none", "preferred_time", "booking_link"):
        assert business_booking_enabled(_biz(booking_mode=mode)) is False
    assert business_booking_enabled(None) is False


# ── get_tools ────────────────────────────────────────────────────


def test_get_tools_calendar_includes_booking_tools() -> None:
    names = {t.name for t in get_tools(mode="calendar")}
    assert "get_availability" in names
    assert "create_booking" in names
    assert "reschedule_booking" in names
    assert "cancel_booking" in names
    assert "update_lead_change_request" not in names
    assert "send_booking_link" not in names


def test_get_tools_non_calendar_excludes_booking_tools() -> None:
    for mode in ("none", "preferred_time", "booking_link"):
        names = {t.name for t in get_tools(mode=mode)}
        assert "get_availability" not in names
        assert "create_booking" not in names
        assert "reschedule_booking" not in names
        assert "cancel_booking" not in names
        # Lead-capture-mode tool must be present so the agent can record
        # reschedule/cancel intent onto a lead.
        assert "update_lead_change_request" in names


def test_get_tools_send_booking_link_only_for_booking_link() -> None:
    for mode in ("none", "preferred_time", "calendar"):
        assert "send_booking_link" not in {t.name for t in get_tools(mode=mode)}
    assert "send_booking_link" in {t.name for t in get_tools(mode="booking_link")}


def test_get_tools_always_includes_base_tools() -> None:
    for mode in ("none", "preferred_time", "booking_link", "calendar"):
        names = {t.name for t in get_tools(mode=mode)}
        assert "search_knowledge" in names
        assert "create_lead" in names
        assert "update_lead_intake" in names
        assert "handoff_to_human" in names


# ── async tests below need a DB ──────────────────────────────────

pytestmark = pytest.mark.asyncio


# ── create_lead preferred_time path ──────────────────────────────


async def _seed_minimal_business(
    db: AsyncSession,
    business_id: uuid.UUID,
    conversation_id: uuid.UUID,
    booking_mode: str | None = None,
) -> None:
    """Seed a business (default booking mode unless ``booking_mode`` is given),
    one service and an open chat conversation."""
    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json={"booking_mode": booking_mode} if booking_mode else {},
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
    await _seed_minimal_business(db, business_id, conversation_id, booking_mode="preferred_time")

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


@pytest.mark.parametrize("recall", [False, True], ids=["new-lead", "re-call-on-existing-lead"])
async def test_create_lead_in_none_mode_drops_preferred_time(
    db: AsyncSession, recall: bool
) -> None:
    """Regression (eval finding F6): in "none" mode a volunteered time must not
    be stored, and the model is told not to promise one."""
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    await _seed_minimal_business(db, business_id, conversation_id, booking_mode="none")
    args = {
        "customer_name": "Pat",
        "customer_phone": "5551111111",
        "service_type": "Furnace Repair",
    }

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        if recall:
            await create_lead.ainvoke(args)
        result = await create_lead.ainvoke({**args, "preferred_time": "sometime next week"})
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    leads = (await db.execute(select(Lead))).scalars().all()
    assert len(leads) == 1
    assert "preferred_time" not in leads[0].intake_json
    assert "requires_booking_followup" not in leads[0].intake_json
    assert result.startswith("IMPORTANT: this business schedules follow-ups itself.")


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


@pytest.mark.parametrize(
    ("phone", "customer_typed", "calling_from", "is_saved"),
    [
        pytest.param("(425) 555-0100", "I'm Dana", None, False, id="invented-business-number"),
        pytest.param("425-555-0100", "It's 425.555.0100", None, True, id="owner-typed-own-number"),
        pytest.param("425-555-0100", "", "+14255550100", True, id="owner-calling-own-line"),
        pytest.param("425-555-0142", "I'm Dana", None, True, id="ordinary-number"),
    ],
)
async def test_create_lead_refuses_the_business_number(
    db: AsyncSession, phone: str, customer_typed: str, calling_from: str | None, is_saved: bool
) -> None:
    """The model has no number yet and fills in the business's own: nothing is saved and
    it's told to ask. Real numbers are saved, even the business's if the customer gave it."""
    business_id, conversation_id = uuid.uuid4(), uuid.uuid4()
    await _seed_minimal_business(db, business_id, conversation_id, booking_mode="calendar")
    business = await db.get(Business, business_id)
    assert business is not None
    business.business_phone = "+14255550100"
    db.add(
        Message(
            conversation_id=conversation_id,
            direction="in",
            sender_type="customer",
            body=customer_typed,
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    token_caller = current_caller_number.set(calling_from)
    try:
        result = await create_lead.ainvoke(
            {"customer_name": "Dana", "customer_phone": phone, "service_type": "Furnace Repair"}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)
        current_caller_number.reset(token_caller)

    assert len((await db.execute(select(Lead))).scalars().all()) == int(is_saved)
    assert ("Ask the customer for their callback number" in result) is not is_saved
