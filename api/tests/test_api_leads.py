"""Endpoint tests for /api/v1/leads.

Runs against in-memory SQLite (fast, hermetic). The test client uses the
dev-fallback auth user so no token setup is needed.

Run:  cd api && make test
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Business, ServiceCatalogItem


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


pytestmark = pytest.mark.asyncio


async def test_list_leads_empty(client: AsyncClient, seed_business: Business) -> None:
    resp = await client.get("/api/v1/leads")
    assert resp.status_code == 200
    assert resp.json() == []


async def test_create_lead(client: AsyncClient, seed_business: Business) -> None:
    payload: dict[str, Any] = {
        "stage": "new",
        "source": "vapi_inbound",
        "intake_json": {"symptom": "no cool air"},
    }
    resp = await client.post("/api/v1/leads", json=payload)
    assert resp.status_code == 201
    data = resp.json()
    assert data["stage"] == "new"
    assert data["source"] == "vapi_inbound"
    assert data["business_id"] == "22222222-2222-2222-2222-222222222222"
    assert "id" in data


async def test_create_lead_includes_service_name(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    service = ServiceCatalogItem(
        business_id=seed_business.id,
        name="Furnace Repair",
        duration_min=90,
    )
    db.add(service)
    await db.flush()

    resp = await client.post(
        "/api/v1/leads",
        json={"stage": "new", "service_id": str(service.id)},
    )
    assert resp.status_code == 201
    assert resp.json()["service_name"] == "Furnace Repair"


async def test_get_lead(client: AsyncClient, seed_business: Business) -> None:
    create_resp = await client.post(
        "/api/v1/leads",
        json={"stage": "new", "source": "web_chat"},
    )
    lead_id = create_resp.json()["id"]

    resp = await client.get(f"/api/v1/leads/{lead_id}")
    assert resp.status_code == 200
    assert resp.json()["id"] == lead_id


async def test_get_lead_not_found(client: AsyncClient, seed_business: Business) -> None:
    resp = await client.get(f"/api/v1/leads/{uuid.uuid4()}")
    assert resp.status_code == 404


async def test_update_lead_stage(client: AsyncClient, seed_business: Business) -> None:
    create_resp = await client.post("/api/v1/leads", json={"stage": "new"})
    lead_id = create_resp.json()["id"]

    resp = await client.patch(f"/api/v1/leads/{lead_id}", json={"stage": "quoted"})
    assert resp.status_code == 200
    assert resp.json()["stage"] == "quoted"


async def test_retired_qualified_stage_is_rejected(
    client: AsyncClient, seed_business: Business
) -> None:
    """The legacy "qualified" stage was retired (folded into "new"): creating or
    moving a lead to it answers 422 and leaves the lead as it was."""
    create_resp = await client.post("/api/v1/leads", json={"stage": "qualified"})
    assert create_resp.status_code == 422
    lead_id = (await client.post("/api/v1/leads", json={"stage": "new"})).json()["id"]
    resp = await client.patch(f"/api/v1/leads/{lead_id}", json={"stage": "qualified"})
    assert resp.status_code == 422
    assert (await client.get(f"/api/v1/leads/{lead_id}")).json()["stage"] == "new"


async def test_list_leads_stage_filter(
    client: AsyncClient, seed_business: Business
) -> None:
    await client.post("/api/v1/leads", json={"stage": "new"})
    await client.post("/api/v1/leads", json={"stage": "booked"})

    resp = await client.get("/api/v1/leads?stage=booked")
    assert resp.status_code == 200
    leads = resp.json()
    assert len(leads) == 1
    assert leads[0]["stage"] == "booked"


async def test_tenant_isolation(client: AsyncClient, seed_business: Business) -> None:
    create_resp = await client.post("/api/v1/leads", json={"stage": "new"})
    lead_id = create_resp.json()["id"]

    # All leads returned belong to the dev-fallback business
    list_resp = await client.get("/api/v1/leads")
    for lead in list_resp.json():
        assert lead["business_id"] == "22222222-2222-2222-2222-222222222222"

    # Fetching by ID also enforces business_id check
    resp = await client.get(f"/api/v1/leads/{lead_id}")
    assert resp.json()["business_id"] == "22222222-2222-2222-2222-222222222222"
