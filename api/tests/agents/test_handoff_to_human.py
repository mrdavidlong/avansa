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

from app.agents.context import (
    current_business_id,
    current_conversation_id,
    current_source,
    db_session,
)
from app.agents.tools.messaging import handoff_to_human
from app.models import Business, Conversation, Customer, Lead, ToolLog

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


async def _invoke_handoff(
    db: AsyncSession,
    conv: Conversation,
    reason: str,
    trigger: str,
    source: str = "vapi_inbound",
    **kwargs,
) -> str:
    """Run the tool with the ContextVars it reads, mirroring the setup in
    test_lead_tools.py (the codebase's convention for invoking a tool
    directly, outside a full agent turn).

    Runs as a phone call by default: the "someone will follow up" reply these
    tests pin is the phone wording. Web chat says "I've asked a team member
    to join this chat" instead (pass source="web_chat")."""
    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(conv.business_id))
    token_conv = current_conversation_id.set(str(conv.id))
    token_source = current_source.set(source)
    try:
        return await handoff_to_human.ainvoke({"reason": reason, "trigger": trigger, **kwargs})
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)
        current_source.reset(token_source)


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
        "customer_name": "",
        "customer_phone": "",
    }
    assert rows[0].output_json == {"status": "escalated", "resolved_phone": None}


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


async def test_handoff_without_contact_info_leaves_customer_unlinked(
    db: AsyncSession,
) -> None:
    """Regression: the original bug — a bare handoff on a brand-new
    conversation left the Inbox showing "Unknown customer" with nothing to
    call back. Confirms the no-args case still behaves exactly like that
    (i.e. this test would have failed before the fix only if the caller
    passed name/phone; it documents the baseline the next two tests build on).
    """
    conv = await _seed_conversation(db)

    await _invoke_handoff(db, conv, "Wants to speak to someone.", "customer_requested")

    await db.refresh(conv)
    assert conv.customer_id is None


async def test_handoff_with_contact_info_links_a_customer_not_a_lead(
    db: AsyncSession,
) -> None:
    """The actual fix: given name+phone on an unlinked conversation, a
    Customer is created and linked so the team has someone to call back — but
    no Lead is created, since an escalation isn't necessarily a service
    request.
    """
    conv = await _seed_conversation(db)

    await _invoke_handoff(
        db,
        conv,
        "Wants to speak to someone.",
        "customer_requested",
        customer_name="Jamie Rivera",
        customer_phone="206-555-0199",
    )

    await db.refresh(conv)
    assert conv.customer_id is not None
    customer = await db.get(Customer, conv.customer_id)
    assert customer is not None
    assert customer.name == "Jamie Rivera"
    assert customer.phone == "+12065550199"  # stored normalized

    lead_count = await db.execute(select(Lead).where(Lead.business_id == conv.business_id))
    assert lead_count.scalars().all() == []


async def test_handoff_with_phone_only_links_a_nameless_customer(db: AsyncSession) -> None:
    """Regression: a caller asked for "name and number" who gave only the
    number had it silently dropped — the conversation page showed Phone "—"
    with the number sitting only in tool_logs. A phone alone must link."""
    conv = await _seed_conversation(db)

    await _invoke_handoff(
        db, conv, "Wants to speak to a human.", "customer_requested", customer_phone="2064579845"
    )

    await db.refresh(conv)
    assert conv.customer_id is not None
    customer = await db.get(Customer, conv.customer_id)
    assert customer is not None
    assert customer.phone == "+12064579845"  # stored normalized
    assert customer.name is None


async def test_handoff_with_phone_only_keeps_a_returning_customers_name(
    db: AsyncSession,
) -> None:
    """A phone-only handoff that matches an existing customer (deduped by
    phone) links to them without blanking the name already on file."""
    conv = await _seed_conversation(db)
    existing = Customer(business_id=conv.business_id, name="Jamie Rivera", phone="+12065550199")
    db.add(existing)
    await db.flush()

    await _invoke_handoff(
        db, conv, "Wants to speak to someone.", "customer_requested", customer_phone="206-555-0199"
    )

    await db.refresh(conv)
    await db.refresh(existing)
    assert conv.customer_id == existing.id
    assert existing.name == "Jamie Rivera"


async def test_handoff_without_contact_info_does_not_promise_a_followup(
    db: AsyncSession,
) -> None:
    """Regression: production showed the agent telling a customer 'a team
    member will follow up shortly' right after the customer interrupted the
    phone-number question to ask for a human — so nobody could actually call
    them back. The tool's return value must not contain that promise when no
    callback number made it onto the conversation.
    """
    conv = await _seed_conversation(db)

    result = await _invoke_handoff(db, conv, "Wants to speak to someone.", "customer_requested")

    assert "follow up with you as soon as they can" not in result
    assert "no callback number" in result
    # Asking comes first; "we can't reach you" is only for a customer who
    # already declined (the eval showed gpt-4o skipping straight to it).
    assert result.index("must ask for their best callback number") < result.index(
        "ALREADY declined"
    )


async def test_handoff_with_contact_info_promises_a_followup(db: AsyncSession) -> None:
    """The counterpart: a callback number captured in this same call is
    enough to make the normal follow-up promise."""
    conv = await _seed_conversation(db)

    result = await _invoke_handoff(
        db,
        conv,
        "Wants to speak to someone.",
        "customer_requested",
        customer_name="Jamie Rivera",
        customer_phone="206-555-0199",
    )

    assert "follow up with you as soon as they can" in result


async def test_handoff_with_already_linked_customer_promises_a_followup(
    db: AsyncSession,
) -> None:
    """A conversation that already has a customer on file (e.g. create_lead
    ran earlier this call) still has a real callback number even though this
    handoff call correctly passes none — the model was told not to re-collect
    it. Must not be mistaken for "no callback number on file"."""
    conv = await _seed_conversation(db)
    existing = Customer(business_id=conv.business_id, name="Jamie Rivera", phone="+12065550100")
    db.add(existing)
    await db.flush()
    conv.customer_id = existing.id
    await db.flush()

    result = await _invoke_handoff(db, conv, "Wants to speak to someone.", "customer_requested")

    assert "follow up with you as soon as they can" in result


async def test_handoff_with_name_only_keeps_the_name_on_the_conversation(
    db: AsyncSession,
) -> None:
    """Regression: production showed "Unknown customer" in the Inbox for a
    customer who gave the name "Tom" but asked for a human before giving a
    phone. No Customer can be created without a phone (they're deduped by
    it), so the name must land on the conversation instead of being lost.
    """
    conv = await _seed_conversation(db)

    await _invoke_handoff(
        db, conv, "Wants to speak to someone.", "customer_requested", customer_name="Tom"
    )

    await db.refresh(conv)
    assert conv.captured_name == "Tom"
    assert conv.customer_name == "Tom"
    assert conv.customer_id is None
    customers = await db.execute(select(Customer).where(Customer.business_id == conv.business_id))
    assert customers.scalars().all() == []


async def test_handoff_with_name_and_phone_does_not_set_captured_name(
    db: AsyncSession,
) -> None:
    """With a phone a real Customer is linked, so the fallback stays unused."""
    conv = await _seed_conversation(db)

    await _invoke_handoff(
        db,
        conv,
        "Wants to speak to someone.",
        "customer_requested",
        customer_name="Jamie Rivera",
        customer_phone="206-555-0199",
    )

    await db.refresh(conv)
    assert conv.customer_id is not None
    assert conv.captured_name is None


async def test_handoff_name_only_does_not_override_a_linked_customer(
    db: AsyncSession,
) -> None:
    """A conversation already linked to a Customer keeps that identity; a
    stray name on a later handoff must not be recorded over it."""
    conv = await _seed_conversation(db)
    existing = Customer(business_id=conv.business_id, name="Original Name", phone="+12065550100")
    db.add(existing)
    await db.flush()
    conv.customer_id = existing.id
    await db.flush()

    await _invoke_handoff(
        db, conv, "Wants to speak to someone.", "customer_requested", customer_name="Someone Else"
    )

    await db.refresh(conv)
    assert conv.captured_name is None


@pytest.mark.parametrize(
    ("linked_name", "captured_name", "expected"),
    [
        ("Linked Name", "Captured Name", "Linked Name"),  # linked Customer wins
        (None, "Captured Name", "Captured Name"),  # no Customer: fallback shows
        ("", "Captured Name", "Captured Name"),  # Customer with blank name: fallback
        (None, None, None),  # nothing known at all
    ],
)
async def test_customer_name_prefers_linked_customer_over_captured_name(
    linked_name: str | None, captured_name: str | None, expected: str | None
) -> None:
    """Conversation.customer_name precedence, independent of the database."""
    conv = Conversation(captured_name=captured_name)
    # customer_name reads the relationship from __dict__ (it's lazy="raise"),
    # so set it the same way an eager load would.
    conv.__dict__["customer"] = (
        Customer(name=linked_name, phone="+12065550100") if linked_name is not None else None
    )
    assert conv.customer_name == expected


async def test_handoff_ignores_contact_info_when_already_linked(db: AsyncSession) -> None:
    """A conversation that already ran create_lead has a customer on file —
    contact args on a later handoff must not overwrite it or create a
    duplicate Customer row.
    """
    conv = await _seed_conversation(db)
    existing = Customer(business_id=conv.business_id, name="Original Name", phone="+12065550100")
    db.add(existing)
    await db.flush()
    conv.customer_id = existing.id
    await db.flush()

    await _invoke_handoff(
        db,
        conv,
        "Wants to speak to someone.",
        "customer_requested",
        customer_name="Someone Else",
        customer_phone="206-555-0200",
    )

    await db.refresh(conv)
    assert conv.customer_id == existing.id
    await db.refresh(existing)
    assert existing.name == "Original Name"
    assert existing.phone == "+12065550100"

    customers = await db.execute(select(Customer).where(Customer.business_id == conv.business_id))
    assert len(customers.scalars().all()) == 1


@pytest.fixture
def owner_alerts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each owner alert handoff_to_human sends, instead of sending it."""
    sent: list[str] = []  # the alert message bodies, in send order

    async def _record(db, business, kind, message, **kwargs) -> None:  # noqa: ANN001
        sent.append(message)

    # Both places an escalation alert can come from: a first escalation goes
    # through the shared escalation service, the "left a callback number"
    # note straight from the tool.
    monkeypatch.setattr("app.agents.tools.messaging.notify_owner", _record)
    monkeypatch.setattr("app.services.escalation.notify_owner", _record)
    return sent


async def test_repeat_handoff_on_an_open_escalation_does_not_re_alert_the_owner(
    db: AsyncSession, owner_alerts: list[str]
) -> None:
    """Regression for eval finding F5: the agent called handoff_to_human on
    every "thanks"/"bye" after escalating, texting the owner each time. While
    the escalation is still open, a repeat call keeps the original reason,
    sends no alert, and tells the model not to escalate again."""
    conv = await _seed_conversation(db)

    await _invoke_handoff(db, conv, "Commercial rooftop unit.", "agent_judgment")
    second = await _invoke_handoff(db, conv, "Customer said thanks.", "agent_judgment")
    third = await _invoke_handoff(db, conv, "Customer said bye.", "agent_judgment")

    assert len(owner_alerts) == 1
    await db.refresh(conv)
    assert conv.escalation_reason == "Commercial rooftop unit."
    rows = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "handoff_to_human")))
        .scalars()
        .all()
    )
    assert [r.output_json["status"] for r in rows] == [
        "escalated",
        "already_escalated",
        "already_escalated",
    ]
    # With no callback number the model is still told to ask for one.
    assert "no callback number" in second
    assert "no callback number" in third


async def test_number_given_after_escalating_alerts_the_owner_once_more(
    db: AsyncSession, owner_alerts: list[str]
) -> None:
    """The first escalation had no way to reach the customer; a number that
    arrives later is news. It is linked, the owner is told once, and the model
    may now promise a follow-up. Further repeats stay silent."""
    conv = await _seed_conversation(db)

    await _invoke_handoff(db, conv, "Wants a person.", "customer_requested")
    with_number = await _invoke_handoff(
        db, conv, "Wants a person.", "customer_requested", customer_phone="206-555-0100"
    )
    repeat = await _invoke_handoff(db, conv, "Customer said thanks.", "customer_requested")

    assert len(owner_alerts) == 2
    assert "left a callback number" in owner_alerts[1]
    assert "follow up with you as soon as they can" in with_number
    assert "Already escalated" in repeat
    await db.refresh(conv)
    assert conv.customer_id is not None
    rows = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "handoff_to_human")))
        .scalars()
        .all()
    )
    assert [r.output_json["status"] for r in rows] == [
        "escalated",
        "callback_number_added",
        "already_escalated",
    ]


async def test_handoff_after_the_owner_marked_it_handled_alerts_again(
    db: AsyncSession, owner_alerts: list[str]
) -> None:
    """A handled escalation followed by a new one is a new problem: alert."""
    conv = await _seed_conversation(
        db,
        escalation_status="handled",
        escalation_reason="Earlier issue, already resolved.",
        escalation_handled_at=datetime.now(UTC),
    )

    await _invoke_handoff(db, conv, "A new, unrelated complaint.", "agent_judgment")

    assert len(owner_alerts) == 1


async def test_repeat_handoff_keeps_a_name_given_without_a_phone(
    db: AsyncSession, owner_alerts: list[str]
) -> None:
    """A name that arrives on a repeat call still reaches the Inbox (as on a
    first escalation), without a second owner alert."""
    conv = await _seed_conversation(db)

    await _invoke_handoff(db, conv, "Wants a person.", "customer_requested")
    await _invoke_handoff(db, conv, "Wants a person.", "customer_requested", customer_name="Sam")

    await db.refresh(conv)
    assert conv.captured_name == "Sam"
    assert len(owner_alerts) == 1
