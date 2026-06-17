"""Endpoint tests for the inbound SMS webhook (POST /api/v1/sms/inbound).

Covers STOP/START opt-out toggling and HELP, plus the TwiML reply shape.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Business, Customer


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


@pytest_asyncio.fixture
async def customer(db: AsyncSession) -> Customer:
    business_id = uuid.uuid4()
    db.add(
        Business(
            id=business_id,
            name="Mike's HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    cust = Customer(business_id=business_id, name="Pat", phone="(425) 555-0100", preferences_json={})
    db.add(cust)
    await db.flush()
    return cust


@pytest.mark.asyncio
async def test_stop_sets_opt_out(client: AsyncClient, db: AsyncSession, customer: Customer) -> None:
    resp = await client.post("/api/v1/sms/inbound", data={"From": "+14255550100", "Body": "STOP"})
    assert resp.status_code == 200
    assert "unsubscribed" in resp.text.lower()
    assert resp.headers["content-type"].startswith("application/xml")

    await db.refresh(customer)
    assert customer.preferences_json.get("sms_opt_out") is True


@pytest.mark.asyncio
async def test_start_clears_opt_out(client: AsyncClient, db: AsyncSession, customer: Customer) -> None:
    customer.preferences_json = {"sms_opt_out": True}
    await db.flush()

    resp = await client.post("/api/v1/sms/inbound", data={"From": "425-555-0100", "Body": "start"})
    assert resp.status_code == 200

    await db.refresh(customer)
    assert "sms_opt_out" not in customer.preferences_json


@pytest.mark.asyncio
async def test_help_replies_without_changing_opt_out(
    client: AsyncClient, db: AsyncSession, customer: Customer
) -> None:
    resp = await client.post("/api/v1/sms/inbound", data={"From": "+14255550100", "Body": "HELP"})
    assert resp.status_code == 200
    assert "stop" in resp.text.lower()

    await db.refresh(customer)
    assert "sms_opt_out" not in customer.preferences_json


@pytest.mark.asyncio
async def test_unknown_body_is_acked(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/sms/inbound", data={"From": "+14255550100", "Body": "hello there"})
    assert resp.status_code == 200
    assert "<Response>" in resp.text
