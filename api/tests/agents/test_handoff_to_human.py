"""Tests for the handoff_to_human tool's escalation write.

Behaviour tests, not prompt tests — see test_handoff_instructions.py for the
wording guards on both prompt surfaces (chat docstring, Vapi schema). This
file exercises what the tool actually does to the conversation row: setting
`escalation_status`/`escalation_trigger`/`escalation_reason`, always writing
the ToolLog audit row regardless, and surviving the non-UUID conversation id
the Vapi path can hand it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.messaging import handoff_to_human
from app.models import Business, Conversation, ToolLog

pytestmark = pytest.mark.asyncio


async def _seed_conversation(db: AsyncSession, **conv_kwargs) -> Conversation:
    """Create a business + conversation, seeding whatever escalation state a
    test needs to start from (e.g. a prior `handled` escalation)."""
    biz = Business(
        id=uuid.uuid4(), name="Test HVAC", vertical="hvac", timezone="America/Los_Angeles"
    )
    db.add(biz)
    await db.flush()

    conv = Conversation(business_id=biz.id, channel="chat", status="open", **conv_kwargs)
    db.add(conv)
    await db.flush()
    return conv


async def _invoke_handoff(db: AsyncSession, conv: Conversation, reason: str, trigger: str) -> str:
    """Run the tool with the ContextVars it reads, mirroring the setup in
    test_lead_tools.py (the codebase's convention for invoking a tool
    directly, outside a full agent turn)."""
    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(conv.business_id))
    token_conv = current_conversation_id.set(str(conv.id))
    try:
        return await handoff_to_human.ainvoke({"reason": reason, "trigger": trigger})
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)


@pytest.mark.parametrize("trigger", ["customer_requested", "agent_judgment"])
async def test_handoff_flags_the_conversation(db: AsyncSession, trigger: str) -> None:
    """Each trigger value writes through to the conversation, verbatim."""
    conv = await _seed_conversation(db)

    await _invoke_handoff(db, conv, "Wants to dispute last month's invoice.", trigger)

    await db.refresh(conv)
    assert conv.escalation_status == "needs_review"
    assert conv.escalation_trigger == trigger
    assert conv.escalation_reason == "Wants to dispute last month's invoice."
    assert conv.escalation_handled_at is None


async def test_handoff_writes_a_tool_log(db: AsyncSession) -> None:
    """The ToolLog audit row is written independently of the conversation flag."""
    conv = await _seed_conversation(db)

    await _invoke_handoff(db, conv, "Asked for a person.", "customer_requested")

    result = await db.execute(select(ToolLog).where(ToolLog.tool_name == "handoff_to_human"))
    rows = result.scalars().all()
    assert len(rows) == 1
    assert rows[0].input_json == {
        "reason": "Asked for a person.",
        "trigger": "customer_requested",
    }
    assert rows[0].output_json == {"status": "escalated"}


async def test_handoff_survives_a_non_uuid_conversation_id(db: AsyncSession) -> None:
    """The Vapi tool-call path falls back to the raw call_id (not a UUID) when
    conversation resolution failed upstream (api/v1/vapi.py:327). The ToolLog
    audit row must still be written even though there's no conversation row to
    flag.
    """
    biz = Business(
        id=uuid.uuid4(), name="Test HVAC", vertical="hvac", timezone="America/Los_Angeles"
    )
    db.add(biz)
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(biz.id))
    token_conv = current_conversation_id.set("call_not_a_uuid_abc123")
    try:
        result = await handoff_to_human.ainvoke(
            {"reason": "Out of scope request.", "trigger": "agent_judgment"}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "Escalation recorded" in result
    log_result = await db.execute(select(ToolLog).where(ToolLog.tool_name == "handoff_to_human"))
    assert len(log_result.scalars().all()) == 1


async def test_reescalating_a_handled_conversation_reopens_it(db: AsyncSession) -> None:
    """A fresh escalation after an owner marked one handled is a NEW problem,
    not a continuation of the resolved one — it must reopen, not be ignored.
    """
    conv = await _seed_conversation(
        db,
        escalation_status="handled",
        escalation_trigger="customer_requested",
        escalation_reason="Earlier issue, already resolved.",
        escalation_handled_at=datetime.now(UTC),
    )

    await _invoke_handoff(db, conv, "A new, unrelated complaint.", "agent_judgment")

    await db.refresh(conv)
    assert conv.escalation_status == "needs_review"
    assert conv.escalation_trigger == "agent_judgment"
    assert conv.escalation_reason == "A new, unrelated complaint."
    assert conv.escalation_handled_at is None
