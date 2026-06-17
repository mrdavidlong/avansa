"""Endpoint tests for POST /api/v1/chat/message."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy import select

from app.core.database import get_db
from app.main import app
from app.models import Agent, Business, Message

BUSINESS_ID = "22222222-2222-2222-2222-222222222222"


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.UUID(BUSINESS_ID),
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    db.add(
        Agent(
            business_id=uuid.UUID(BUSINESS_ID),
            type="concierge",
            opening_message=(
                "Hello, welcome to Mike's HVAC. What can we do for you today? "
                "Just let us know"
            ),
            tone="friendly_concise",
            use_knowledge=True,
            voice_agent_enabled=False,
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


pytestmark = pytest.mark.asyncio


async def test_chat_first_turn(client: AsyncClient, seed_business: Business) -> None:
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "hello"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "reply" in data
    assert "conversation_id" in data
    assert len(data["conversation_id"]) > 0


async def test_chat_continues_conversation(client: AsyncClient, seed_business: Business) -> None:
    first = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "hello"},
    )
    conv_id = first.json()["conversation_id"]

    second = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "I need AC repair", "conversation_id": conv_id},
    )
    assert second.status_code == 200
    assert second.json()["conversation_id"] == conv_id


async def test_chat_unknown_business(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": str(uuid.uuid4()), "message": "hello"},
    )
    assert resp.status_code == 404


async def test_chat_invalid_business_id(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": "not-a-uuid", "message": "hello"},
    )
    assert resp.status_code == 422


async def test_chat_first_turn_persists_opening_greeting(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    """A new conversation should start with the AI greeting the widget showed."""
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "furnace repair"},
    )
    conv_id = resp.json()["conversation_id"]

    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == uuid.UUID(conv_id))
        .order_by(Message.created_at)
    )
    messages = result.scalars().all()

    # First message is the persisted AI greeting, then the customer's message.
    assert messages[0].sender_type == "ai"
    assert messages[0].direction == "out"
    assert messages[0].body == (
        "Hello, welcome to Mike's HVAC. What can we do for you today? "
        "Just let us know"
    )
    assert messages[1].sender_type == "customer"
    assert messages[1].body == "furnace repair"


async def test_chat_config_uses_agent_opening_message(
    client: AsyncClient, seed_business: Business
) -> None:
    resp = await client.get(f"/api/v1/chat/config?business_id={BUSINESS_ID}")

    assert resp.status_code == 200
    assert resp.json()["opening_message"] == (
        "Hello, welcome to Mike's HVAC. What can we do for you today? "
        "Just let us know"
    )
