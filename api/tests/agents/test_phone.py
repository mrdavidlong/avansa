"""Tests for phone-number validation in agent tools (app.agents.tools.phone).

Regression for 2026-10-01: a caller answered "this number" when asked for a
phone number, and create_lead saved the literal text "this phone number" as
the customer's phone. Prod also held a 9-digit and an 11-digit mis-transcription.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import graph as graph_mod
from app.agents.context import current_caller_number
from app.agents.tools.phone import (
    INVALID_PHONE_MESSAGE,
    normalize_phone,
    phone_match_variants,
    resolve_customer_phone,
)
from app.models import Business, Conversation, Customer, ToolLog


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("(206) 555-0123", "+12065550123"),
        ("206.555.0123", "+12065550123"),
        ("2065550123", "+12065550123"),
        ("1-206-555-0123", "+12065550123"),
        ("+1 206 555 0123", "+12065550123"),
        # Exchange starting with 1: not a real exchange, but the kind of fake
        # number used in testing, so it must still be accepted.
        ("206-123-4578", "+12061234578"),
        ("+44 7700 900123", "+447700900123"),
        ("", None),
        (None, None),
        ("this phone number", None),
        ("206123457", None),  # 9 digits (seen in prod)
        ("42508306497", None),  # 11 digits not starting with 1 (seen in prod)
        ("123-555-0100", None),  # area code can't start with 1
        ("+1 123 555 0100", None),
    ],
)
def test_normalize_phone(raw: str | None, expected: str | None) -> None:
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize(
    ("raw", "caller_id", "expected"),
    [
        # A real number always wins over caller ID.
        ("425-555-0100", "+12065550199", "+14255550100"),
        # Words pointing at the caller's own line use caller ID.
        ("this number", "+12065550199", "+12065550199"),
        ("the one I'm calling from", "+12065550199", "+12065550199"),
        # No usable caller ID: nothing to fall back on.
        ("this number", None, None),
        ("this number", "anonymous", None),
        # Empty means "not collected yet" and must not be filled silently.
        ("", "+12065550199", None),
    ],
)
def test_resolve_customer_phone(raw: str, caller_id: str | None, expected: str | None) -> None:
    token = current_caller_number.set(caller_id)
    try:
        assert resolve_customer_phone(raw) == expected
    finally:
        current_caller_number.reset(token)


@pytest.mark.parametrize(
    ("e164", "expected"),
    [
        (
            "+12065550123",
            [
                "+12065550123",
                "2065550123",
                "12065550123",
                "206-555-0123",
                "(206) 555-0123",
                "206.555.0123",
            ],
        ),
        ("+447700900123", ["+447700900123"]),
    ],
)
def test_phone_match_variants(e164: str, expected: list[str]) -> None:
    assert phone_match_variants(e164) == expected


async def _seed_call(db: AsyncSession, *, existing_phone: str | None = None) -> tuple[str, str]:
    """Create a business and an open phone conversation, optionally with an
    existing customer stored under ``existing_phone`` (in its legacy format)."""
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
    if existing_phone is not None:
        db.add(Customer(business_id=business_id, name="Daniel", phone=existing_phone))
    db.add(
        Conversation(id=conversation_id, business_id=business_id, channel="phone", status="open")
    )
    await db.flush()
    return str(business_id), str(conversation_id)


async def _create_lead_on_call(
    db: AsyncSession, business_id: str, conversation_id: str, phone: str, caller_number: str | None
) -> str:
    """Run create_lead the way a live Vapi call does, caller ID included."""
    return await graph_mod.run_vapi_tool_call(
        business_id=business_id,
        conversation_id=conversation_id,
        tool_name="create_lead",
        tool_inputs={
            "customer_name": "Daniel",
            "customer_phone": phone,
            "service_type": "AC repair",
        },
        db=db,
        caller_number=caller_number,
    )


@pytest.mark.asyncio
async def test_create_lead_this_number_uses_caller_id(db: AsyncSession) -> None:
    business_id, conversation_id = await _seed_call(db)

    await _create_lead_on_call(
        db, business_id, conversation_id, "this phone number", "+12065550199"
    )

    customers = (
        (await db.execute(select(Customer).where(Customer.business_id == uuid.UUID(business_id))))
        .scalars()
        .all()
    )
    assert [c.phone for c in customers] == ["+12065550199"]


@pytest.mark.asyncio
async def test_create_lead_rejects_non_number_without_caller_id(db: AsyncSession) -> None:
    business_id, conversation_id = await _seed_call(db)

    result = await _create_lead_on_call(db, business_id, conversation_id, "this phone number", None)

    assert result == INVALID_PHONE_MESSAGE
    customers = (
        (await db.execute(select(Customer).where(Customer.business_id == uuid.UUID(business_id))))
        .scalars()
        .all()
    )
    assert customers == []
    log = (await db.execute(select(ToolLog).where(ToolLog.tool_name == "create_lead"))).scalar_one()
    assert log.error == "invalid_phone"


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_phone", ["2065550199", "206-555-0199", "+12065550199"])
async def test_create_lead_matches_returning_customer_in_any_stored_format(
    db: AsyncSession, legacy_phone: str
) -> None:
    business_id, conversation_id = await _seed_call(db, existing_phone=legacy_phone)

    await _create_lead_on_call(db, business_id, conversation_id, "(206) 555-0199", None)

    customers = (
        (await db.execute(select(Customer).where(Customer.business_id == uuid.UUID(business_id))))
        .scalars()
        .all()
    )
    assert len(customers) == 1  # matched, not duplicated
