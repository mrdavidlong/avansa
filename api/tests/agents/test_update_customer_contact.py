"""Tests for the update_customer_contact agent tool.

This tool persists a caller's OWN corrected contact details (most often a
changed phone number) to the customer record, so future follow-ups reach them.
It is distinct from send_booking_link's one-off customer_phone arg, which only
sets the destination of a single text and never mutates the customer on file.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import (
    current_business_id,
    current_conversation_id,
    current_source,
    db_session,
)
from app.agents.tools import get_tools
from app.agents.tools.lead_tools import update_customer_contact
from app.models import Business, ContactEdit, Conversation, Customer, ToolLog


async def _seed(db: AsyncSession, *, with_customer: bool = True) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID | None]:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    db.add(
        Business(
            id=business_id,
            name="Mike's HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json={"hours": {}, "booking_mode": "none"},
        )
    )
    customer_id = None
    if with_customer:
        customer_id = uuid.uuid4()
        db.add(
            Customer(
                id=customer_id,
                business_id=business_id,
                name="Pat",
                phone="+14255550100",
                email=None,
                preferences_json={},
            )
        )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            customer_id=customer_id,
            channel="phone",
            status="open",
        )
    )
    await db.flush()
    return business_id, conversation_id, customer_id


def _ctx(business_id: uuid.UUID, conversation_id: uuid.UUID, db: AsyncSession):
    return (
        db_session.set(db),
        current_business_id.set(str(business_id)),
        current_conversation_id.set(str(conversation_id)),
        current_source.set("vapi_inbound"),
    )


def _reset(tokens) -> None:
    db_session.reset(tokens[0])
    current_business_id.reset(tokens[1])
    current_conversation_id.reset(tokens[2])
    current_source.reset(tokens[3])


# ── gating ───────────────────────────────────────────────────────


def test_update_customer_contact_available_in_all_modes() -> None:
    for mode in ("none", "preferred_time", "booking_link", "calendar"):
        names = {t.name for t in get_tools(mode=mode)}
        assert "update_customer_contact" in names, mode


# ── behavior ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_updates_phone_on_file(db: AsyncSession) -> None:
    business_id, conversation_id, customer_id = await _seed(db)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await update_customer_contact.ainvoke({"phone": "4258308220"})
    finally:
        _reset(tokens)

    assert "status=ok" in result
    customer = await db.get(Customer, customer_id)
    assert customer.phone == "+14258308220"  # stored normalized

    # Tool log captures what changed.
    logs = (
        await db.execute(select(ToolLog).where(ToolLog.tool_name == "update_customer_contact"))
    ).scalars().all()
    assert len(logs) == 1
    assert logs[0].output_json["changed"] == ["phone"]


@pytest.mark.asyncio
async def test_updates_name_and_email_only_when_given(db: AsyncSession) -> None:
    business_id, conversation_id, customer_id = await _seed(db)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await update_customer_contact.ainvoke({"name": "Patricia", "email": "pat@x.co"})
    finally:
        _reset(tokens)

    assert "status=ok" in result
    customer = await db.get(Customer, customer_id)
    assert customer.name == "Patricia"
    assert customer.email == "pat@x.co"
    assert customer.phone == "+14255550100"  # untouched


@pytest.mark.asyncio
async def test_noop_when_nothing_changed(db: AsyncSession) -> None:
    # Passing the same value already on file is a no-op (no log, no mutation).
    business_id, conversation_id, _ = await _seed(db)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await update_customer_contact.ainvoke({"phone": "(425) 555-0100"})
    finally:
        _reset(tokens)

    assert "noop" in result.lower()
    logs = (
        await db.execute(select(ToolLog).where(ToolLog.tool_name == "update_customer_contact"))
    ).scalars().all()
    assert logs == []


@pytest.mark.asyncio
async def test_guides_when_no_customer_yet(db: AsyncSession) -> None:
    # No customer linked to the conversation — the tool tells the agent to
    # create_lead first rather than silently doing nothing.
    business_id, conversation_id, _ = await _seed(db, with_customer=False)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await update_customer_contact.ainvoke({"phone": "4258308220"})
    finally:
        _reset(tokens)

    assert "create_lead" in result


@pytest.mark.asyncio
async def test_ai_changes_land_in_the_contact_edit_history(db: AsyncSession) -> None:
    """A caller corrects their number and name with the AI: both changes are in the
    contact's edit history as edited_by="ai", with the old and new values, so the
    Contacts page shows owner and AI edits in one place."""
    business_id, conversation_id, customer_id = await _seed(db)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        await update_customer_contact.ainvoke({"phone": "4258308220", "name": "Patricia"})
    finally:
        _reset(tokens)

    edits = (
        await db.execute(select(ContactEdit).where(ContactEdit.customer_id == customer_id))
    ).scalars().all()
    by_field = {edit.field: edit for edit in edits}
    assert set(by_field) == {"phone", "name"}
    assert (by_field["phone"].old_value, by_field["phone"].new_value) == (
        "+14255550100",
        "+14258308220",
    )
    assert (by_field["name"].old_value, by_field["name"].new_value) == ("Pat", "Patricia")
    assert all(edit.edited_by == "ai" and edit.edited_by_user_id is None for edit in edits)
