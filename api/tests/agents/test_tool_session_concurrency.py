"""Parallel tool calls must not corrupt or lose writes on the shared DB session.

When the model emits several tool calls in one assistant message, LangGraph runs
them concurrently against the single AsyncSession held in `db_session`. Before
`serialize_session`, a `create_lead` + `get_availability` turn could silently drop
the `conversations.state_json["last_offered_slots"]` write — which blanked the next
turn's booking state and led the agent to tell a customer a wide-open day was fully
booked.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, time, timedelta

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import graph as graph_mod
from app.agents.context import (
    current_business_id,
    current_conversation_id,
    db_session,
    serialize_session,
    tool_session_lock,
)
from app.agents.tools import create_lead, get_availability, get_tools
from app.models import (
    Agent,
    Business,
    Conversation,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
)

# A weekday a week out: far enough that no slot is in the past, and the seeded
# 8am–6pm window gives the tool plenty of slots to return.
TARGET_DAY = date.today() + timedelta(days=7)


async def _seed_calendar_business(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    """Create a booking-enabled business with one provider available on TARGET_DAY.

    Returns:
        (business_id, conversation_id) for driving the agent under test.
    """
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    provider_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json={"booking_mode": "calendar"},
        )
    )
    db.add(
        Agent(
            business_id=business_id,
            type="concierge",
            tone="friendly_concise",
            use_knowledge=False,
            voice_agent_enabled=True,
        )
    )
    db.add(
        ServiceCatalogItem(
            id=uuid.uuid4(), business_id=business_id, name="AC Repair", duration_min=90
        )
    )
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=TARGET_DAY.weekday(),
            start_time=time(8, 0),
            end_time=time(18, 0),
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            state_json={},
        )
    )
    await db.flush()
    return business_id, conversation_id


def _lead_args() -> dict[str, str]:
    return {
        "customer_name": "Tom",
        "customer_phone": "4250830649",
        "service_type": "AC Repair",
        "urgency": "emergency",
        "address": "100 Main Street, Bellevue WA",
    }


def _availability_args() -> dict[str, str]:
    return {"service_type": "AC Repair", "date_preference": TARGET_DAY.isoformat()}


@pytest.mark.asyncio
async def test_parallel_tool_calls_in_one_turn_keep_offered_slots(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: the exact production turn — create_lead and get_availability together."""
    business_id, conversation_id = await _seed_calendar_business(db)

    class ParallelToolAgent:
        """Stands in for LangGraph's ToolNode fanning out two tool calls at once."""

        async def ainvoke(self, payload, config=None):  # noqa: ANN001, ANN202 - test double
            lead_result, availability_result = await asyncio.gather(
                create_lead.ainvoke(_lead_args()),
                get_availability.ainvoke(_availability_args()),
            )
            assert "Unable to" not in lead_result, lead_result
            assert "Unable to" not in availability_result, availability_result
            return {"messages": [AIMessage(content="ok")]}

    monkeypatch.setattr(graph_mod, "_build_llm", lambda: object())
    monkeypatch.setattr(graph_mod, "create_react_agent", lambda **kwargs: ParallelToolAgent())

    await graph_mod.run_chat_turn(
        business_id=str(business_id),
        conversation_id=str(conversation_id),
        user_message="100 Main Street, Bellevue WA",
        prior_messages=[],
        db=db,
    )

    conversation = await db.get(Conversation, conversation_id)
    state = conversation.state_json or {}
    assert state.get("last_offered_slots"), "offered slots were lost by the concurrent tool call"
    assert state["last_offered_slots"][0]["service_name"] == "AC Repair"
    # The other tool's write must survive too — both belong to the same turn.
    assert conversation.lead_id is not None


@pytest.mark.asyncio
async def test_gathered_tools_do_not_hit_concurrent_session_use(db: AsyncSession) -> None:
    """The lock alone is enough — no agent runtime involved."""
    business_id, conversation_id = await _seed_calendar_business(db)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    token_lock = tool_session_lock.set(asyncio.Lock())
    try:
        results = await asyncio.gather(
            create_lead.ainvoke(_lead_args()),
            get_availability.ainvoke(_availability_args()),
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)
        tool_session_lock.reset(token_lock)

    assert all("concurrent operations are not permitted" not in r for r in results)
    conversation = await db.get(Conversation, conversation_id)
    assert (conversation.state_json or {}).get("last_offered_slots")


@pytest.mark.asyncio
async def test_tools_still_run_without_a_lock(db: AsyncSession) -> None:
    """The Vapi webhook path sets no lock (one tool per request) and must still work."""
    business_id, conversation_id = await _seed_calendar_business(db)
    assert tool_session_lock.get() is None

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await get_availability.ainvoke(_availability_args())
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert TARGET_DAY.strftime("%A %B %-d") in result


@pytest.mark.parametrize("tool", get_tools(mode="calendar") + get_tools(mode="booking_link"))
def test_serialize_session_keeps_the_tool_contract_intact(tool) -> None:  # noqa: ANN001
    """The decorator must be invisible to LangChain — the Vapi schema is generated from it."""
    assert tool.description, f"{tool.name} lost its description"
    assert tool.args_schema is not None, f"{tool.name} lost its args schema"
    assert "kwargs" not in tool.args_schema.model_json_schema()["properties"], (
        f"{tool.name} exposes the wrapper's signature instead of its own"
    )


@pytest.mark.asyncio
async def test_serialize_session_serializes_overlapping_bodies() -> None:
    """Two decorated coroutines never overlap while the lock is set."""
    overlapping = False
    running = 0

    @serialize_session
    async def guarded() -> None:
        nonlocal overlapping, running
        running += 1
        overlapping = overlapping or running > 1
        await asyncio.sleep(0)  # yield — an unguarded body would interleave here
        running -= 1

    token_lock = tool_session_lock.set(asyncio.Lock())
    try:
        await asyncio.gather(*(guarded() for _ in range(5)))
    finally:
        tool_session_lock.reset(token_lock)

    assert not overlapping
