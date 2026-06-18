"""Tests for AgentConfigService — system prompt rendering and Vapi JSON shape."""

from __future__ import annotations

import json
import re
import uuid

import pytest
import pytest_asyncio
import respx
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.config import AgentConfigService
from app.models import Agent, Business, Conversation, ServiceCatalogItem

BUSINESS_ID = uuid.uuid4()
_svc = AgentConfigService()


@pytest_asyncio.fixture
async def seeded(db: AsyncSession):
    """Seed a business with a concierge agent and two services."""
    biz = Business(
        id=BUSINESS_ID,
        name="Glow Med Spa",
        timezone="America/New_York",
        vertical="medspa",
        plan="standard",
        settings_json={
            "address": "Miami, FL",
            "hours": {
                "Mon–Sat": {"open": "10:00 AM", "close": "7:00 PM"},
            },
            # Exercise the full booking toolset in the rendered Vapi assistant.
            "booking_mode": "calendar",
        },
    )
    db.add(biz)

    db.add(
        Agent(
            business_id=BUSINESS_ID,
            type="concierge",
            instructions="Always mention our loyalty program.",
            tone="warm",
            use_knowledge=True,
            voice_agent_enabled=True,
        )
    )

    for name, pmin, pmax in [
        ("Botox Consultation", 0, 0),
        ("HydraFacial", 150, 250),
    ]:
        db.add(
            ServiceCatalogItem(
                business_id=BUSINESS_ID,
                name=name,
                duration_min=45,
                price_range_min=pmin or None,
                price_range_max=pmax or None,
                intake_schema_json={},
                resources_required_json={},
            )
        )

    await db.flush()
    return biz


@pytest.mark.asyncio
async def test_render_system_prompt_contains_business_name(db: AsyncSession, seeded: Business) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    assert "Glow Med Spa" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_contains_services(db: AsyncSession, seeded: Business) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    assert "HydraFacial" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_prioritizes_structured_service_data(
    db: AsyncSession, seeded: Business
) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)

    assert "Source priority" in prompt
    assert "authoritative for service names, service durations, and service price ranges" in prompt
    assert "If search_knowledge conflicts" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_contains_owner_instructions(db: AsyncSession, seeded: Business) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    assert "loyalty program" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_warm_tone(db: AsyncSession, seeded: Business) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    # warm tone block is present
    assert "empathetic" in prompt.lower() or "warm" in prompt.lower()


@pytest.mark.asyncio
async def test_render_system_prompt_includes_current_time(db: AsyncSession, seeded: Business) -> None:
    # Web chat is rendered fresh per conversation, so it should ground the agent
    # with the current date AND time (e.g. greetings, "are you open now?").
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    assert "Today is" in prompt
    # The time portion ("at H:MM AM/PM") distinguishes this from the date-only form.
    assert re.search(r"Today is .+ at \d{1,2}:\d{2} (?:AM|PM)", prompt)


@pytest.mark.asyncio
async def test_render_system_prompt_rechecks_unlisted_exact_times(
    db: AsyncSession, seeded: Business
) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)

    assert "asks about a specific time that was NOT in the slots you just offered" in prompt
    assert "Call get_availability again with the same date plus that exact time" in prompt
    assert "do not answer from the old list" in prompt
    assert "A little earlier" in prompt
    assert "not earliest in the day" in prompt
    assert "surface ALL returned near-time options up to THREE" in prompt
    assert "exact, nearest earlier, and nearest later" in prompt
    assert "Little earlier/later requests should present the two nearest returned options" in prompt
    assert "asks for the earliest/first or latest/last available slot on a day" in prompt
    assert 'same date plus "earliest"' in prompt
    assert 'same date plus "latest"' in prompt
    assert "carry the latest/last preference to that new day" in prompt


@pytest.mark.asyncio
async def test_conversation_state_prompt_warns_last_slots_are_not_complete(
    db: AsyncSession, seeded: Business
) -> None:
    from app.agents.graph import _build_conversation_state_prompt

    conversation_id = uuid.uuid4()
    db.add(
        Conversation(
            id=conversation_id,
            business_id=BUSINESS_ID,
            channel="web",
            external_thread_id="thread_state_prompt",
            state_json={
                "last_offered_slots": [
                    {
                        "label": "Monday June 22, 8:00 AM to 9:30 AM",
                        "service_name": "Botox Consultation",
                        "provider_id": str(uuid.uuid4()),
                        "start_time": "2026-06-22T15:00:00+00:00",
                    }
                ]
            },
        )
    )
    await db.flush()

    prompt = await _build_conversation_state_prompt(
        business_id=str(BUSINESS_ID),
        conversation_id=str(conversation_id),
        db=db,
    )

    assert prompt is not None
    assert "not a complete list for the whole day" in prompt
    assert "specific time not listed here" in prompt
    assert "call get_availability again" in prompt
    assert "a little earlier/later" in prompt
    assert "earliest or first available slot on that day" in prompt
    assert "latest or last available slot on that day" in prompt
    assert "carry that latest/last preference to the new day" in prompt


@pytest.mark.asyncio
async def test_render_vapi_assistant_valid_shape(db: AsyncSession, seeded: Business) -> None:
    from app.core.config import settings

    original_webhook_url = settings.webhook_url
    original_webhook_secret = settings.vapi_webhook_secret
    settings.webhook_url = "https://example.ngrok-free.dev"  # type: ignore[assignment]
    # Pin secret=None so this test owns the "no secret configured" branch
    # and the with-secret branch lives in its own test below.
    settings.vapi_webhook_secret = None  # type: ignore[assignment]

    try:
        vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    finally:
        settings.webhook_url = original_webhook_url  # type: ignore[assignment]
        settings.vapi_webhook_secret = original_webhook_secret  # type: ignore[assignment]

    assert vapi_json["model"]["provider"] in ("anthropic", "openai")
    assert vapi_json["model"]["model"]  # non-empty string
    assert vapi_json["transcriber"]["provider"] == "deepgram"
    assert vapi_json["server"] == {
        "url": "https://example.ngrok-free.dev/api/v1/vapi/webhook",
        "timeoutSeconds": 20,
    }
    assert "serverUrl" not in vapi_json
    assert "firstMessage" in vapi_json
    # System prompt in the messages array.
    system_msg = vapi_json["model"]["messages"][0]
    assert system_msg["role"] == "system"
    assert len(system_msg["content"]) > 100
    # Business name in metadata.
    assert vapi_json["metadata"]["business_id"] == str(BUSINESS_ID)


@pytest.mark.asyncio
async def test_render_vapi_assistant_does_not_include_copyable_lead_id_example(
    db: AsyncSession, seeded: Business
) -> None:
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    tools_json = json.dumps(vapi_json["model"]["tools"])

    assert "4448d3f4-ce8d-439d-aca3-4283f2f7b4c9" not in tools_json
    assert "do not invent or copy example IDs" in tools_json


@pytest.mark.asyncio
async def test_render_vapi_assistant_never_writes_server_secret(
    db: AsyncSession, seeded: Business
) -> None:
    """Webhook auth is configured org-level in Vapi (Bearer credential), not
    per-assistant. Even when VAPI_WEBHOOK_SECRET is set, the rendered
    assistant JSON must not include server.secret — that would create a
    second source of truth for the secret and break the single-rotation
    contract. Paired with the comment in agent_config_service.py."""
    from app.core.config import settings

    orig_url, orig_secret = settings.webhook_url, settings.vapi_webhook_secret
    settings.webhook_url = "https://example.ngrok-free.dev"  # type: ignore[assignment]
    settings.vapi_webhook_secret = "abc-shared-secret"  # type: ignore[assignment]
    try:
        vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    finally:
        settings.webhook_url = orig_url  # type: ignore[assignment]
        settings.vapi_webhook_secret = orig_secret  # type: ignore[assignment]

    assert vapi_json["server"]["url"] == "https://example.ngrok-free.dev/api/v1/vapi/webhook"
    assert "secret" not in vapi_json["server"]


@pytest.mark.asyncio
async def test_render_vapi_search_tool_does_not_override_structured_service_data(
    db: AsyncSession, seeded: Business
) -> None:
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    tools_json = json.dumps(vapi_json["model"]["tools"])

    assert "Use results as supplemental context" in tools_json
    assert "service price ranges" in tools_json
    assert "take precedence if there is any conflict" in tools_json


@pytest.mark.asyncio
async def test_render_vapi_assistant_contains_prompt(db: AsyncSession, seeded: Business) -> None:
    """The Vapi system prompt should contain business name and service names."""
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    system_content = vapi_json["model"]["messages"][0]["content"]
    assert "Glow Med Spa" in system_content
    assert "HydraFacial" in system_content
    assert "Today's date:" not in system_content
    # VAPI Liquid date expression — resolved at call time, not a static date string
    assert 'Today is {{ "now" | date:' in system_content
    assert "get_availability" in system_content


@pytest.mark.asyncio
async def test_render_vapi_assistant_uses_agent_opening_message(
    db: AsyncSession, seeded: Business
) -> None:
    result = await db.execute(
        select(Agent).where(Agent.business_id == BUSINESS_ID, Agent.type == "concierge")
    )
    agent = result.scalar_one()
    agent.opening_message = "Welcome to Glow Med Spa. How can I help today?"
    await db.flush()

    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)

    assert vapi_json["firstMessage"] == "Welcome to Glow Med Spa. How can I help today?"


@pytest.mark.asyncio
async def test_render_vapi_assistant_uses_default_opening_message(
    db: AsyncSession, seeded: Business
) -> None:
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)

    assert vapi_json["firstMessage"] == "Hi, you've reached Glow Med Spa. How can I help you today?"


@pytest.mark.asyncio
async def test_render_vapi_assistant_when_concierge_disabled(
    db: AsyncSession, seeded: Business
) -> None:
    result = await db.execute(
        select(Agent).where(Agent.business_id == BUSINESS_ID, Agent.type == "concierge")
    )
    agent = result.scalar_one()
    agent.voice_agent_enabled = False
    await db.flush()

    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)

    assert "currently paused" in vapi_json["firstMessage"]
    assert vapi_json["model"]["tools"] == []
    assert vapi_json["metadata"]["voice_agent_enabled"] is False


@pytest.mark.asyncio
@respx.mock
async def test_deploy_to_vapi_calls_post_api(db: AsyncSession, seeded: Business) -> None:
    """deploy_to_vapi POSTs to Vapi API and stores the returned assistant_id."""
    import os
    os.environ.setdefault("VAPI_API_KEY", "test-key")

    # Mock the Vapi POST endpoint.
    respx.post("https://api.vapi.ai/assistant").mock(
        return_value=httpx.Response(201, json={"id": "asst_test123", "name": "test"})
    )

    from app.core.config import settings
    original_key = settings.vapi_api_key
    settings.vapi_api_key = "test-key"  # type: ignore[assignment]

    try:
        result = await _svc.deploy_to_vapi(str(BUSINESS_ID), db)
    finally:
        settings.vapi_api_key = original_key  # type: ignore[assignment]

    assert result.vapi_assistant_id == "asst_test123"
    assert result.deployed_at


@pytest.mark.asyncio
async def test_render_prompt_graceful_with_no_services(db: AsyncSession) -> None:
    """System prompt renders even when the business has no catalog items."""
    biz_id = uuid.uuid4()
    db.add(
        Business(
            id=biz_id,
            name="Empty Biz",
            timezone="UTC",
            vertical="test",
            plan="pilot",
        )
    )
    await db.flush()

    prompt = await _svc.render_system_prompt(str(biz_id), db)
    assert "Empty Biz" in prompt
    # Should still render a complete prompt (no crash).
    assert len(prompt) > 50


@pytest.mark.asyncio
async def test_booking_link_mode_grounds_real_url_in_prompt(db: AsyncSession) -> None:
    """booking_link mode must inject the owner's actual URL into the web-chat
    prompt so the agent copies it verbatim instead of hallucinating a placeholder
    like example.com (regression: the model was inventing booking links)."""
    biz_id = uuid.uuid4()
    db.add(
        Business(
            id=biz_id,
            name="Mike's HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json={
                "booking_mode": "booking_link",
                "booking_link_url": "https://calendly.com/mikes-hvac/repair",
            },
        )
    )
    await db.flush()

    prompt = await _svc.render_system_prompt(str(biz_id), db)
    # The real URL is present and grounded for the agent to copy.
    assert "https://calendly.com/mikes-hvac/repair" in prompt
    # And the prompt explicitly warns against inventing a placeholder.
    assert "example.com" in prompt
    # booking_link customers self-schedule on the link, so the agent must NOT
    # ask for a preferred time (regression: it was asking "when would you prefer?").
    assert "Preferred appointment day and time window" not in prompt
    assert "Do NOT ask for a preferred time" in prompt
