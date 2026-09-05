"""Endpoint tests for /api/v1/conversations."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Business, Conversation, Customer, Lead, Message

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    await db.flush()
    return biz


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)


async def test_list_conversations_includes_summary_fields(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    customer = Customer(
        id=uuid.uuid4(),
        business_id=seed_business.id,
        name="Robert Jones",
        phone="2061236622",
    )
    lead = Lead(id=uuid.uuid4(), business_id=seed_business.id, customer_id=customer.id)
    conversation = Conversation(
        id=uuid.uuid4(),
        business_id=seed_business.id,
        customer_id=customer.id,
        lead_id=lead.id,
        channel="phone",
        status="closed",
    )
    db.add_all([customer, lead, conversation])
    await db.flush()
    db.add(
        Message(
            conversation_id=conversation.id,
            direction="in",
            sender_type="customer",
            body="Thank you.",
        )
    )
    await db.flush()

    resp = await client.get("/api/v1/conversations")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["customer_name"] == "Robert Jones"
    assert data[0]["customer_phone"] == "2061236622"
    assert data[0]["lead_id"] == str(lead.id)
    assert data[0]["latest_message_body"] == "Thank you."


async def _seed_conversation_with_message(
    db: AsyncSession, business: Business, body: str = "Nobody called me back."
) -> Conversation:
    """A minimal open chat conversation with one customer message."""
    conversation = Conversation(
        id=uuid.uuid4(),
        business_id=business.id,
        channel="chat",
        status="open",
    )
    db.add(conversation)
    await db.flush()
    db.add(
        Message(
            conversation_id=conversation.id,
            direction="in",
            sender_type="customer",
            body=body,
        )
    )
    await db.flush()
    return conversation


async def test_get_conversation_scores_and_returns_sentiment(
    client: AsyncClient, db: AsyncSession, seed_business: Business, monkeypatch
) -> None:
    """Opening a conversation scores it lazily and surfaces it in the payload."""
    from app.agents import sentiment as sentiment_mod
    from app.agents.sentiment import ConversationSentiment

    conversation = await _seed_conversation_with_message(db, seed_business)

    async def _fake_score(_db, _conversation_id):
        return ConversationSentiment(
            sentiment="frustrated", score=21, reason="Customer was left waiting."
        )

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _fake_score)

    resp = await client.get(f"/api/v1/conversations/{conversation.id}")

    assert resp.status_code == 200
    sentiment = resp.json()["sentiment"]
    assert sentiment["label"] == "frustrated"
    assert sentiment["score"] == 21
    assert sentiment["reason"] == "Customer was left waiting."


async def test_get_conversation_survives_sentiment_failure(
    client: AsyncClient, db: AsyncSession, seed_business: Business, monkeypatch
) -> None:
    """A scoring failure must never break the inbox — 200 with no sentiment."""
    from app.agents import sentiment as sentiment_mod

    conversation = await _seed_conversation_with_message(db, seed_business)

    async def _boom(_db, _conversation_id):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _boom)

    resp = await client.get(f"/api/v1/conversations/{conversation.id}")

    assert resp.status_code == 200
    assert resp.json()["sentiment"] is None


async def test_get_conversation_is_tenant_scoped(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """A conversation belonging to another business 404s and is never scored."""
    other = Business(
        id=uuid.uuid4(),
        name="Rival Plumbing",
        timezone="America/Los_Angeles",
        vertical="plumbing",
        plan="standard",
    )
    db.add(other)
    await db.flush()
    conversation = await _seed_conversation_with_message(db, other)

    resp = await client.get(f"/api/v1/conversations/{conversation.id}")

    assert resp.status_code == 404
    assert conversation.state_json.get("sentiment") is None
