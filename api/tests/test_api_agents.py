"""Endpoint tests for /api/v1/agents."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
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
