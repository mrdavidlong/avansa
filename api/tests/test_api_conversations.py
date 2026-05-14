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
