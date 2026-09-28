"""Tests for deterministic web-chat availability refinement detection."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import graph as graph_mod
from app.agents.graph import (
    _availability_refinement_from_message,
    _format_near_time_availability_reply,
    _format_near_time_reply_from_state,
)
from app.models import Agent, Business, Conversation, Provider, ProviderAvailability, ServiceCatalogItem


def _conversation_with_slots():
    return SimpleNamespace(
        state_json={
            "last_offered_slots": [
                {
                    "service_name": "Furnace Repair",
                    "local_start_time": "8:00 AM",
                },
                {
                    "service_name": "Furnace Repair",
                    "local_start_time": "8:30 AM",
                },
            ]
        }
    )


def test_availability_refinement_detects_latest_followup() -> None:
    assert _availability_refinement_from_message("what's the latest?", _conversation_with_slots()) == (
        "Furnace Repair",
        "what's the latest?",
    )


def test_availability_refinement_detects_date_followup() -> None:
    assert _availability_refinement_from_message("how about Tuesday?", _conversation_with_slots()) == (
        "Furnace Repair",
        "how about Tuesday?",
    )


def test_availability_refinement_detects_unoffered_exact_time() -> None:
    assert _availability_refinement_from_message("do you have 4pm?", _conversation_with_slots()) == (
        "Furnace Repair",
        "do you have 4pm?",
    )


def test_availability_refinement_detects_relative_followup_without_time() -> None:
    assert _availability_refinement_from_message("how about a little earlier?", _conversation_with_slots()) == (
        "Furnace Repair",
        "how about a little earlier?",
    )


def test_availability_refinement_detects_nearby_time_followup() -> None:
    assert _availability_refinement_from_message("what other times close to 5pm?", _conversation_with_slots()) == (
        "Furnace Repair",
        "what other times close to 5pm?",
    )


def test_availability_refinement_detects_bare_unoffered_exact_time() -> None:
    assert _availability_refinement_from_message("how about 5pm?", _conversation_with_slots()) == (
        "Furnace Repair",
        "how about 5pm?",
    )


def test_availability_refinement_detects_nearby_time_even_when_anchor_was_offered() -> None:
    conversation = SimpleNamespace(
        state_json={
            "last_offered_slots": [
                {
                    "service_name": "Furnace Repair",
                    "local_start_time": "1:30 PM",
                },
                {
                    "service_name": "Furnace Repair",
                    "local_start_time": "2:00 PM",
                },
            ]
        }
    )

    assert _availability_refinement_from_message("around 2pm?", conversation) == (
        "Furnace Repair",
        "around 2pm?",
    )


def test_availability_refinement_ignores_offered_exact_time_acceptance() -> None:
    assert _availability_refinement_from_message("8am works", _conversation_with_slots()) is None


def test_availability_refinement_ignores_clear_slot_acceptance() -> None:
    assert _availability_refinement_from_message("the first one works", _conversation_with_slots()) is None


def test_availability_refinement_ignores_non_booking_detail() -> None:
    assert _availability_refinement_from_message(
        "the furnace is making a rattling sound",
        _conversation_with_slots(),
    ) is None


@pytest.mark.asyncio
async def test_run_chat_turn_prefetch_tells_model_to_surface_three_near_time_options(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pytz

    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)
    local_tz = pytz.timezone("America/Los_Angeles")
    prior_start = local_tz.localize(datetime.combine(target_day, time(8, 0))).astimezone(timezone.utc)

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
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="Furnace Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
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
            state_json={
                "last_offered_slots": [
                    {
                        "service_name": "Furnace Repair",
                        "provider_id": str(provider_id),
                        "start_time": prior_start.isoformat(),
                        "local_date": target_day.isoformat(),
                        "local_start_time": "8:00 AM",
                    }
                ]
            },
        )
    )
    await db.flush()

    class FakeAgent:
        async def ainvoke(self, payload, config=None):
            raise AssertionError("near-time availability should be formatted deterministically")
            return {"messages": [AIMessage(content="ok")]}

    monkeypatch.setattr(graph_mod, "_build_llm", lambda: object())
    monkeypatch.setattr(graph_mod, "create_react_agent", lambda **kwargs: FakeAgent())

    reply = await graph_mod.run_chat_turn(
        business_id=str(business_id),
        conversation_id=str(conversation_id),
        user_message="around 1pm?",
        prior_messages=[],
        db=db,
    )

    assert "Here are the available slots around 1:00 PM" in reply
    assert "- 12:30 PM to 2:00 PM" in reply
    assert "- 1:00 PM to 2:30 PM" in reply
    assert "- 1:30 PM to 3:00 PM" in reply


@pytest.mark.asyncio
async def test_run_chat_turn_near_time_refetches_even_when_anchor_time_was_offered(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pytz

    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)
    local_tz = pytz.timezone("America/Los_Angeles")
    offered_starts = [
        local_tz.localize(datetime.combine(target_day, time(13, 30))).astimezone(timezone.utc),
        local_tz.localize(datetime.combine(target_day, time(14, 0))).astimezone(timezone.utc),
    ]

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
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="Furnace Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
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
            state_json={
                "last_offered_slots": [
                    {
                        "label": "stale",
                        "service_name": "Furnace Repair",
                        "provider_id": str(provider_id),
                        "start_time": start.isoformat(),
                        "local_date": target_day.isoformat(),
                        "local_start_time": start.astimezone(local_tz).strftime("%-I:%M %p"),
                    }
                    for start in offered_starts
                ]
            },
        )
    )
    await db.flush()

    class FakeAgent:
        async def ainvoke(self, payload, config=None):
            raise AssertionError("near-time availability should be prefetched deterministically")

    monkeypatch.setattr(graph_mod, "_build_llm", lambda: object())
    monkeypatch.setattr(graph_mod, "create_react_agent", lambda **kwargs: FakeAgent())

    reply = await graph_mod.run_chat_turn(
        business_id=str(business_id),
        conversation_id=str(conversation_id),
        user_message="around 2pm?",
        prior_messages=[],
        db=db,
    )

    assert "- 2:00 PM to 3:30 PM" in reply
    assert "- 1:30 PM to 3:00 PM" in reply
    assert "- 2:30 PM to 4:00 PM" in reply
    assert reply.count("\n- ") == 3


@pytest.mark.asyncio
async def test_run_chat_turn_near_time_returns_two_when_only_two_are_bookable(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pytz

    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)
    local_tz = pytz.timezone("America/Los_Angeles")
    prior_start = local_tz.localize(datetime.combine(target_day, time(8, 0))).astimezone(timezone.utc)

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
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="Furnace Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
            start_time=time(13, 30),
            end_time=time(15, 30),
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            state_json={
                "last_offered_slots": [
                    {
                        "service_name": "Furnace Repair",
                        "provider_id": str(provider_id),
                        "start_time": prior_start.isoformat(),
                        "local_date": target_day.isoformat(),
                        "local_start_time": "8:00 AM",
                    }
                ]
            },
        )
    )
    await db.flush()

    class FakeAgent:
        async def ainvoke(self, payload, config=None):
            raise AssertionError("near-time availability should be formatted deterministically")

    monkeypatch.setattr(graph_mod, "_build_llm", lambda: object())
    monkeypatch.setattr(graph_mod, "create_react_agent", lambda **kwargs: FakeAgent())

    reply = await graph_mod.run_chat_turn(
        business_id=str(business_id),
        conversation_id=str(conversation_id),
        user_message="around 2pm?",
        prior_messages=[],
        db=db,
    )

    assert "- 2:00 PM to 3:30 PM" in reply
    assert "- 1:30 PM to 3:00 PM" in reply
    assert "- 2:30 PM to 4:00 PM" not in reply
    assert reply.count("\n- ") == 2


@pytest.mark.asyncio
async def test_run_chat_turn_postprocesses_agent_tool_result_that_dropped_third_near_time_slot(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)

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
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="Furnace Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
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

    class FakeAgent:
        async def ainvoke(self, payload, config=None):
            from app.agents.tools import get_availability

            await get_availability.ainvoke(
                {
                    "service_type": "Furnace Repair",
                    "date_preference": f"{target_day.isoformat()} around 2pm",
                }
            )
            return {
                "messages": [
                    AIMessage(
                        content=(
                            "Here are the available slots around 2:00 PM: "
                            "1:30 PM to 3:00 PM and 2:00 PM to 3:30 PM."
                        )
                    )
                ]
            }

    monkeypatch.setattr(graph_mod, "_build_llm", lambda: object())
    monkeypatch.setattr(graph_mod, "create_react_agent", lambda **kwargs: FakeAgent())

    reply = await graph_mod.run_chat_turn(
        business_id=str(business_id),
        conversation_id=str(conversation_id),
        user_message="around 2pm?",
        prior_messages=[],
        db=db,
    )

    assert "- 2:00 PM to 3:30 PM" in reply
    assert "- 1:30 PM to 3:00 PM" in reply
    assert "- 2:30 PM to 4:00 PM" in reply
    assert reply.count("\n- ") == 3


def test_format_near_time_availability_reply_includes_every_numbered_slot() -> None:
    reply = _format_near_time_availability_reply(
        "around 2pm?",
        "\n".join(
            [
                "Available slots for Furnace Repair:",
                "Around/close-to request: present every numbered slot below to the customer, up to three options.",
                "  1. Friday June 19, 2:00 PM to 3:30 PM with Mike Patterson | provider_id=1 | start_time=2026-06-19T21:00:00+00:00",
                "  2. Friday June 19, 1:30 PM to 3:00 PM with Mike Patterson | provider_id=1 | start_time=2026-06-19T20:30:00+00:00",
                "  3. Friday June 19, 2:30 PM to 4:00 PM with Mike Patterson | provider_id=1 | start_time=2026-06-19T21:30:00+00:00",
            ]
        ),
    )

    assert reply is not None
    assert "- 2:00 PM to 3:30 PM" in reply
    assert "- 1:30 PM to 3:00 PM" in reply
    assert "- 2:30 PM to 4:00 PM" in reply


def test_format_near_time_availability_reply_allows_only_two_when_only_two_bookable() -> None:
    reply = _format_near_time_availability_reply(
        "around 2pm?",
        "\n".join(
            [
                "Available slots for Furnace Repair:",
                "Around/close-to request: present every numbered slot below to the customer, up to three options.",
                "  1. Friday June 19, 2:00 PM to 3:30 PM with Mike Patterson | provider_id=1 | start_time=2026-06-19T21:00:00+00:00",
                "  2. Friday June 19, 1:30 PM to 3:00 PM with Mike Patterson | provider_id=1 | start_time=2026-06-19T20:30:00+00:00",
            ]
        ),
    )

    assert reply is not None
    assert "- 2:00 PM to 3:30 PM" in reply
    assert "- 1:30 PM to 3:00 PM" in reply
    assert reply.count("\n- ") == 2


def test_format_near_time_availability_reply_ignores_little_earlier_results() -> None:
    reply = _format_near_time_availability_reply(
        "a little earlier than 2pm?",
        "\n".join(
            [
                "Available slots for Furnace Repair:",
                "Little earlier/later request: present every numbered slot below to the customer, up to two options.",
                "  1. Friday June 19, 1:30 PM to 3:00 PM with Mike Patterson | provider_id=1 | start_time=2026-06-19T20:30:00+00:00",
                "  2. Friday June 19, 1:00 PM to 2:30 PM with Mike Patterson | provider_id=1 | start_time=2026-06-19T20:00:00+00:00",
            ]
        ),
    )

    assert reply is None


def test_format_near_time_reply_from_state_includes_saved_near_time_slots() -> None:
    conversation = SimpleNamespace(
        state_json={
            "last_availability_intent": {"relative_direction": "near"},
            "last_offered_slots": [
                {"label": "Friday June 19, 2:00 PM to 3:30 PM"},
                {"label": "Friday June 19, 1:30 PM to 3:00 PM"},
                {"label": "Friday June 19, 2:30 PM to 4:00 PM"},
            ],
        }
    )

    reply = _format_near_time_reply_from_state("around 2pm?", conversation)

    assert reply is not None
    assert "- 2:00 PM to 3:30 PM" in reply
    assert "- 1:30 PM to 3:00 PM" in reply
    assert "- 2:30 PM to 4:00 PM" in reply


def test_format_near_time_reply_from_state_ignores_directional_relative_slots() -> None:
    conversation = SimpleNamespace(
        state_json={
            "last_availability_intent": {"relative_direction": "before"},
            "last_offered_slots": [
                {"label": "Friday June 19, 1:30 PM to 3:00 PM"},
                {"label": "Friday June 19, 1:00 PM to 2:30 PM"},
            ],
        }
    )

    assert _format_near_time_reply_from_state("a little earlier than 2pm?", conversation) is None
