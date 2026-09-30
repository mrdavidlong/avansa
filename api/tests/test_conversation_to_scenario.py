"""Tests for scripts/conversation_to_scenario.py (production → golden draft).

Planned cases:
- happy path: booking mode, customer turns only and in order, name/phone
  redacted in facts and turns (several phone formats), empty expected;
- the draft is refused by the scenario loader until expected is filled in,
  and loads once it is;
- wrong tenant and unknown id are refused identically;
- a conversation with no customer record keeps its turns unchanged.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, Conversation, Customer, Message, default_business_settings
from evals.schema import ScenarioLoadError, load_scenario
from scripts.conversation_to_scenario import (
    SYNTHETIC_NAME,
    SYNTHETIC_PHONE,
    ConversationNotFoundError,
    build_scenario_draft,
)

BIZ = uuid.UUID("22222222-2222-2222-2222-222222222222")
OTHER_BIZ = uuid.UUID("33333333-3333-3333-3333-333333333333")
T0 = datetime(2026, 9, 29, 17, 0, tzinfo=UTC)


async def _seed(db: AsyncSession, *, with_customer: bool = True) -> uuid.UUID:
    for business_id, mode in ((BIZ, "preferred_time"), (OTHER_BIZ, "calendar")):
        db.add(
            Business(
                id=business_id,
                name=f"Biz {mode}",
                vertical="hvac",
                settings_json={**default_business_settings(), "booking_mode": mode},
            )
        )
    customer_id = None
    if with_customer:
        customer = Customer(business_id=BIZ, name="Jordan Real", phone="+14255550142")
        db.add(customer)
        await db.flush()
        customer_id = customer.id
    conversation = Conversation(
        business_id=BIZ, customer_id=customer_id, channel="chat", status="open"
    )
    db.add(conversation)
    await db.flush()
    bodies = [
        ("ai", "Hi, how can I help?"),
        ("customer", "My AC is dead. I'm Jordan Real."),
        ("ai", "Sorry! Best number?"),
        ("customer", "(425) 555-0142, or text +1 425 555 0142"),
        ("customer", "Jordan here again, thursday works"),
    ]
    for i, (sender, body) in enumerate(bodies):
        db.add(
            Message(
                conversation_id=conversation.id,
                direction="in" if sender == "customer" else "out",
                sender_type=sender,
                body=body,
                created_at=T0 + timedelta(seconds=i),
            )
        )
    await db.flush()
    return conversation.id


async def test_happy_path_builds_redacted_draft(db: AsyncSession) -> None:
    conversation_id = await _seed(db)

    draft = await build_scenario_draft(db, BIZ, conversation_id)

    assert draft["booking_mode"] == "preferred_time"
    assert draft["expected"] == []
    assert draft["facts"]["name"] == SYNTHETIC_NAME
    assert draft["facts"]["phone"] == SYNTHETIC_PHONE
    assert draft["fixed_turns"] == [
        f"My AC is dead. I'm {SYNTHETIC_NAME}.",
        f"{SYNTHETIC_PHONE}, or text {SYNTHETIC_PHONE}",
        f"{SYNTHETIC_NAME} here again, thursday works",
    ]
    assert not any("Jordan" in turn or "0142" in turn for turn in draft["fixed_turns"])


async def test_draft_is_refused_until_expected_is_filled(db: AsyncSession, tmp_path: Path) -> None:
    draft = await build_scenario_draft(db, BIZ, await _seed(db))
    path = tmp_path / f"{draft['id']}.json"

    path.write_text(json.dumps(draft))
    with pytest.raises(ScenarioLoadError, match="expected"):
        load_scenario(path)

    draft["expected"] = [{"check": "no_booking"}]
    path.write_text(json.dumps(draft))
    assert load_scenario(path).fixed_turns == draft["fixed_turns"]


@pytest.mark.parametrize(
    "business_id, conversation_id",
    [
        pytest.param(OTHER_BIZ, None, id="wrong-tenant"),
        pytest.param(BIZ, uuid.uuid4(), id="unknown-id"),
    ],
)
async def test_refuses_other_tenant_and_unknown_id(
    db: AsyncSession, business_id: uuid.UUID, conversation_id: uuid.UUID | None
) -> None:
    real_id = await _seed(db)

    with pytest.raises(ConversationNotFoundError, match="not found for business"):
        await build_scenario_draft(db, business_id, conversation_id or real_id)


async def test_without_customer_record_turns_are_unchanged(db: AsyncSession) -> None:
    draft = await build_scenario_draft(db, BIZ, await _seed(db, with_customer=False))
    assert draft["fixed_turns"][0] == "My AC is dead. I'm Jordan Real."


async def test_captured_name_is_redacted_without_customer_record(db: AsyncSession) -> None:
    conversation_id = await _seed(db, with_customer=False)
    conversation = await db.get(Conversation, conversation_id)
    conversation.captured_name = "Jordan"
    await db.flush()

    draft = await build_scenario_draft(db, BIZ, conversation_id)

    assert draft["fixed_turns"][0] == f"My AC is dead. I'm {SYNTHETIC_NAME} Real."
    assert draft["fixed_turns"][2] == f"{SYNTHETIC_NAME} here again, thursday works"
