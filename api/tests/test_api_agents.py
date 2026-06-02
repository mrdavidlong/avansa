"""Endpoint tests for /api/v1/agents."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Agent, Business

BUSINESS_ID = "22222222-2222-2222-2222-222222222222"


@pytest_asyncio.fixture
async def seed_business_with_agents(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.UUID(BUSINESS_ID),
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    for agent_type in ("concierge", "qualification", "booking", "followup"):
        db.add(
            Agent(
                business_id=uuid.UUID(BUSINESS_ID),
                type=agent_type,
                tone="friendly_concise",
                voice_agent_enabled=True,
            )
        )
    await db.flush()
    return biz


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_list_agents(client: AsyncClient, seed_business_with_agents: Business) -> None:
    resp = await client.get("/api/v1/agents")
    assert resp.status_code == 200
    agents = resp.json()
    assert len(agents) == 4
    types = {a["type"] for a in agents}
    assert types == {"concierge", "qualification", "booking", "followup"}


@pytest.mark.asyncio
async def test_get_agent(client: AsyncClient, seed_business_with_agents: Business, db: AsyncSession) -> None:
    from sqlalchemy import select
    result = await db.execute(
        select(Agent).where(
            Agent.business_id == uuid.UUID(BUSINESS_ID),
            Agent.type == "concierge",
        )
    )
    agent = result.scalar_one()

    resp = await client.get(f"/api/v1/agents/{agent.id}")
    assert resp.status_code == 200
    assert resp.json()["type"] == "concierge"


@pytest.mark.asyncio
async def test_update_agent_instructions(
    client: AsyncClient, seed_business_with_agents: Business, db: AsyncSession
) -> None:
    from sqlalchemy import select
    result = await db.execute(
        select(Agent).where(
            Agent.business_id == uuid.UUID(BUSINESS_ID),
            Agent.type == "concierge",
        )
    )
    agent = result.scalar_one()

    resp = await client.patch(
        f"/api/v1/agents/{agent.id}",
        json={"instructions": "Always mention our 10% new customer discount."},
    )
    assert resp.status_code == 200
    assert "discount" in resp.json()["instructions"]


@pytest.mark.asyncio
async def test_update_agent_tone(
    client: AsyncClient, seed_business_with_agents: Business, db: AsyncSession
) -> None:
    from sqlalchemy import select
    result = await db.execute(
        select(Agent).where(
            Agent.business_id == uuid.UUID(BUSINESS_ID),
            Agent.type == "concierge",
        )
    )
    agent = result.scalar_one()

    resp = await client.patch(f"/api/v1/agents/{agent.id}", json={"tone": "professional"})
    assert resp.status_code == 200
    assert resp.json()["tone"] == "professional"


@pytest.mark.asyncio
async def test_update_agent_opening_message(
    client: AsyncClient, seed_business_with_agents: Business, db: AsyncSession
) -> None:
    from sqlalchemy import select
    result = await db.execute(
        select(Agent).where(
            Agent.business_id == uuid.UUID(BUSINESS_ID),
            Agent.type == "concierge",
        )
    )
    agent = result.scalar_one()

    resp = await client.patch(
        f"/api/v1/agents/{agent.id}",
        json={"opening_message": "Thanks for calling Mike's HVAC. How can I help?"},
    )
    assert resp.status_code == 200
    assert resp.json()["opening_message"] == "Thanks for calling Mike's HVAC. How can I help?"


@pytest.mark.asyncio
async def test_get_agent_wrong_business(
    client: AsyncClient, db: AsyncSession
) -> None:
    """A random agent_id that doesn't belong to the dev business returns 404."""
    resp = await client.get(f"/api/v1/agents/{uuid.uuid4()}")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_preview_system_prompt(
    client: AsyncClient, seed_business_with_agents: Business
) -> None:
    resp = await client.get("/api/v1/agents/preview/system-prompt")
    assert resp.status_code == 200
    prompt = resp.json()["system_prompt"]
    assert "Mike's HVAC" in prompt
    assert len(prompt) > 100


@pytest.mark.asyncio
async def test_preview_vapi_assistant(
    client: AsyncClient, seed_business_with_agents: Business
) -> None:
    resp = await client.get("/api/v1/agents/preview/vapi-assistant")
    assert resp.status_code == 200
    data = resp.json()
    assert data["model"]["provider"] in ("anthropic", "openai")
    assert "firstMessage" in data


# ── /provision-phone ─────────────────────────────────────────────────────────
# These two tests pin down the idempotency contract that the script and the
# UI button share: "provisioned" requires BOTH the number and the Vapi id.
# A display-only value (e.g. a stale seed placeholder) must not be treated
# as already-provisioned, or a real Vapi number can never be created.


@pytest.mark.asyncio
async def test_provision_phone_idempotent_when_fully_provisioned(
    client: AsyncClient,
    seed_business_with_agents: Business,
    db: AsyncSession,
) -> None:
    """If both number AND id are present, return the existing number — no Vapi call."""
    seed_business_with_agents.settings_json = {
        **(seed_business_with_agents.settings_json or {}),
        "vapi_phone_number": "+14258328394",
        "vapi_phone_number_id": "vapi-id-already-set",
        "vapi_assistant_id": "asst-already-deployed",
    }
    await db.flush()

    # No respx mock — if the endpoint hits Vapi here, respx-less httpx will
    # fail the test with a connection error, which is the assertion we want.
    resp = await client.post("/api/v1/agents/provision-phone")
    assert resp.status_code == 200
    assert resp.json() == {"phone_number": "+14258328394"}


@pytest.mark.asyncio
@respx.mock
async def test_provision_phone_treats_stale_placeholder_as_unprovisioned(
    client: AsyncClient,
    seed_business_with_agents: Business,
    db: AsyncSession,
) -> None:
    """A display-only vapi_phone_number with no id is stale — must re-provision."""
    seed_business_with_agents.settings_json = {
        **(seed_business_with_agents.settings_json or {}),
        # Legacy seed placeholder shape: display string, no id.
        "vapi_phone_number": "(206) 828 9680",
        # Pre-set vapi_assistant_id so the endpoint skips the deploy step
        # — this test is scoped to the phone-provision code path only.
        "vapi_assistant_id": "asst-already-deployed",
    }
    await db.flush()

    from app.core.config import settings as app_settings

    original_key = app_settings.vapi_api_key
    app_settings.vapi_api_key = "test-key"  # type: ignore[assignment]

    route = respx.post("https://api.vapi.ai/phone-number").mock(
        return_value=httpx.Response(
            201,
            json={"id": "new-vapi-phone-id", "number": "+14258328394"},
        )
    )

    try:
        resp = await client.post("/api/v1/agents/provision-phone")
    finally:
        app_settings.vapi_api_key = original_key  # type: ignore[assignment]

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"phone_number": "+14258328394"}
    # The stale placeholder did NOT short-circuit the endpoint.
    assert route.called, "Vapi should have been called because the id was missing"

    # And the new id was persisted alongside the new number.
    await db.refresh(seed_business_with_agents)
    assert seed_business_with_agents.settings_json["vapi_phone_number_id"] == "new-vapi-phone-id"
    assert seed_business_with_agents.settings_json["vapi_phone_number"] == "+14258328394"
