"""Tests for recognizing a returning customer (lead_tools._find_or_create_customer).

Regression for 2026-10-01: a caller who gave the same phone number as an
existing customer but a different name ("Susan", then "Tom") silently renamed
the existing record, so Susan's lead showed "Tom" while its summary said
"Susan". A returning customer now needs a matching phone AND a compatible name.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import graph as graph_mod
from app.agents.tools.lead_tools import (
    _find_or_create_customer,
    _names_compatible,
    clean_customer_name,
)
from app.models import Business, Conversation, Customer

PHONE = "+14251112233"


@pytest.mark.parametrize(
    ("stored", "given", "expected"),
    [
        ("Susan", "Susan", True),
        ("Susan", "susan", True),
        ("Tom Baker", "Tom  Baker.", True),
        (None, "Tom", True),
        ("Tom", None, True),
        ("", "Tom", True),
        ("Tom", "Tom Baker", True),
        ("Tom Baker", "Tom", True),
        ("Susan", "Tom", False),
        ("Tom Baker", "Tom Smith", False),
        ("Thomas", "Tom", False),
    ],
)
def test_names_compatible(stored: str | None, given: str | None, expected: bool) -> None:
    assert _names_compatible(stored, given) is expected


async def _business(db: AsyncSession) -> uuid.UUID:
    business_id = uuid.uuid4()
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
    await db.flush()
    return business_id


async def _customers(db: AsyncSession, business_id: uuid.UUID) -> list[Customer]:
    result = await db.execute(
        select(Customer).where(Customer.business_id == business_id).order_by(Customer.created_at)
    )
    return list(result.scalars().all())


@pytest.mark.asyncio
async def test_same_phone_different_name_creates_a_separate_customer_end_to_end(
    db: AsyncSession,
) -> None:
    """The founder's test: two calls from one phone, "Susan" then "Tom", both
    giving 425-111-2233. Two customers, and Susan's record keeps her name."""
    business_id = await _business(db)
    for name in ("Susan", "Tom"):
        conversation_id = uuid.uuid4()
        db.add(
            Conversation(
                id=conversation_id, business_id=business_id, channel="phone", status="open"
            )
        )
        await db.flush()
        await graph_mod.run_vapi_tool_call(
            business_id=str(business_id),
            conversation_id=str(conversation_id),
            tool_name="create_lead",
            tool_inputs={
                "customer_name": name,
                "customer_phone": "425-111-2233",
                "service_type": "AC repair",
            },
            db=db,
            caller_number="+14258308220",
        )

    customers = await _customers(db, business_id)
    assert [(c.name, c.phone) for c in customers] == [("Susan", PHONE), ("Tom", PHONE)]


@pytest.mark.parametrize(
    ("stored_name", "given_name", "expected_count", "expected_first_name"),
    [
        ("Susan", "Susan", 1, "Susan"),  # same person returning
        ("Tom", "Tom Baker", 1, "Tom Baker"),  # fuller name is filled in
        ("Tom Baker", "Tom", 1, "Tom Baker"),  # shorter name doesn't overwrite
        (None, "Pat", 1, "Pat"),  # nameless record gets the name
        ("Tom Baker", "Tom Smith", 2, "Tom Baker"),  # different person, original untouched
    ],
)
@pytest.mark.asyncio
async def test_returning_customer_matching(
    db: AsyncSession,
    stored_name: str | None,
    given_name: str,
    expected_count: int,
    expected_first_name: str,
) -> None:
    business_id = await _business(db)
    db.add(Customer(business_id=business_id, name=stored_name, phone=PHONE))
    await db.flush()

    await _find_or_create_customer(db, business_id, given_name, PHONE)

    customers = await _customers(db, business_id)
    assert len(customers) == expected_count
    assert customers[0].name == expected_first_name


@pytest.mark.asyncio
async def test_phone_only_returns_the_oldest_customer_with_that_number(db: AsyncSession) -> None:
    business_id = await _business(db)
    susan = await _find_or_create_customer(db, business_id, "Susan", PHONE)
    await _find_or_create_customer(db, business_id, "Tom", PHONE)

    found = await _find_or_create_customer(db, business_id, None, PHONE)

    assert found.id == susan.id
    assert len(await _customers(db, business_id)) == 2


@pytest.mark.asyncio
async def test_shared_phone_matches_the_customer_with_the_given_name(db: AsyncSession) -> None:
    business_id = await _business(db)
    await _find_or_create_customer(db, business_id, "Susan", PHONE)
    tom = await _find_or_create_customer(db, business_id, "Tom", PHONE)

    found = await _find_or_create_customer(db, business_id, "Tom", PHONE)

    assert found.id == tom.id
    assert len(await _customers(db, business_id)) == 2


@pytest.mark.asyncio
async def test_same_phone_at_another_business_is_a_separate_customer(db: AsyncSession) -> None:
    first_business, second_business = await _business(db), await _business(db)
    first = await _find_or_create_customer(db, first_business, "Susan", PHONE)

    second = await _find_or_create_customer(db, second_business, "Susan", PHONE)

    assert second.id != first.id
    assert second.business_id == second_business


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("Pat", "Pat"),
        ("  Tom Baker  ", "Tom Baker"),
        ("Noneil", "Noneil"),  # contains "none" but is a real name
        ("unknown", None),
        ("Unknown.", None),
        (" N/A ", None),
        ("Caller", None),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_clean_customer_name(given: str | None, expected: str | None) -> None:
    assert clean_customer_name(given) == expected


@pytest.mark.asyncio
async def test_placeholder_name_is_not_saved_for_a_new_caller(db: AsyncSession) -> None:
    """Regression (2026-10-02): the agent never got the caller's name and
    passed "unknown", which was saved as the name and texted as "Hi unknown"."""
    business_id = await _business(db)

    customer = await _find_or_create_customer(db, business_id, "unknown", PHONE)

    assert customer.name is None


@pytest.mark.asyncio
async def test_placeholder_name_matches_the_caller_already_on_file(db: AsyncSession) -> None:
    """ "unknown" is no name, so it reuses Pat's record (not a second customer)
    and leaves Pat's name alone."""
    business_id = await _business(db)
    pat = await _find_or_create_customer(db, business_id, "Pat", PHONE)

    found = await _find_or_create_customer(db, business_id, "unknown", PHONE)

    assert found.id == pat.id
    assert [c.name for c in await _customers(db, business_id)] == ["Pat"]
