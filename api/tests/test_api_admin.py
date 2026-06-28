"""Endpoint tests for the platform-admin role + business switcher.

Verifies:
- Regular owner gets 403 on /admin/* and only sees their own business data.
- Platform admin without ``X-Avansa-Acting-Business-Id`` is scoped to their
  home business.
- Platform admin with the header gets data from the target business.
- Every business switch writes a ``tool_logs`` row tagged
  ``admin_business_switch``.

Strategy: exercise the real ``get_current_user`` via the dev fallback. With
``ENV=dev`` (the test default), no Authorization header returns the dev owner
unless ``X-Avansa-Dev-Admin: 1`` is also set, in which case the dev admin
(``platform_admin=True``) is returned. The acting-business header path —
including the audit-log write — runs as in production.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import ACTING_BUSINESS_HEADER
from app.core.database import get_db
from app.main import app
from app.models import Business, Lead, ToolLog

# Match the dev fallback in app/core/auth.py.
BIZ_A = uuid.UUID("22222222-2222-2222-2222-222222222222")
BIZ_B = uuid.UUID("22222222-2222-2222-2222-222222222223")

OWNER_HEADERS: dict[str, str] = {}
ADMIN_HEADERS: dict[str, str] = {"X-Avansa-Dev-Admin": "1"}


@pytest_asyncio.fixture
async def seed_two_businesses(db: AsyncSession) -> tuple[Business, Business]:
    a = Business(
        id=BIZ_A,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    b = Business(
        id=BIZ_B,
        name="Glow Med Spa",
        timezone="America/Los_Angeles",
        vertical="med_spa",
        plan="pilot",
    )
    db.add_all([a, b])
    db.add(Lead(business_id=BIZ_A, stage="qualified", source="vapi_inbound"))
    db.add(Lead(business_id=BIZ_B, stage="new", source="web_chat"))
    await db.flush()
    return a, b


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


# ── Tenant isolation for non-admins ─────────────────────────────────────────


async def test_owner_cannot_list_all_businesses(client: AsyncClient, seed_two_businesses) -> None:
    resp = await client.get("/api/v1/admin/businesses", headers=OWNER_HEADERS)
    assert resp.status_code == 403


async def test_owner_sees_only_own_leads(client: AsyncClient, seed_two_businesses) -> None:
    resp = await client.get("/api/v1/leads", headers=OWNER_HEADERS)
    assert resp.status_code == 200
    leads = resp.json()
    assert len(leads) == 1
    assert leads[0]["business_id"] == str(BIZ_A)


async def test_owner_acting_header_ignored_not_honored(
    client: AsyncClient, seed_two_businesses
) -> None:
    """A non-admin's acting header is inert: ignored, never honored. Pointing it
    at BIZ_B must NOT leak BIZ_B's data — the request stays scoped to the
    owner's own business (BIZ_A). We ignore rather than 403 so a stale cookie
    from a prior admin session doesn't brick the dashboard for a non-admin."""
    resp = await client.get(
        "/api/v1/leads",
        headers={**OWNER_HEADERS, ACTING_BUSINESS_HEADER: str(BIZ_B)},
    )
    assert resp.status_code == 200
    leads = resp.json()
    assert len(leads) == 1
    assert leads[0]["business_id"] == str(BIZ_A)


# ── Platform admin behavior ─────────────────────────────────────────────────


async def test_admin_without_header_scoped_to_home(
    client: AsyncClient, seed_two_businesses
) -> None:
    resp = await client.get("/api/v1/leads", headers=ADMIN_HEADERS)
    assert resp.status_code == 200
    leads = resp.json()
    assert len(leads) == 1
    assert leads[0]["business_id"] == str(BIZ_A)


async def test_admin_with_header_sees_target_business(
    client: AsyncClient, seed_two_businesses
) -> None:
    resp = await client.get(
        "/api/v1/leads",
        headers={**ADMIN_HEADERS, ACTING_BUSINESS_HEADER: str(BIZ_B)},
    )
    assert resp.status_code == 200
    leads = resp.json()
    assert len(leads) == 1
    assert leads[0]["business_id"] == str(BIZ_B)


async def test_admin_list_businesses(client: AsyncClient, seed_two_businesses) -> None:
    resp = await client.get("/api/v1/admin/businesses", headers=ADMIN_HEADERS)
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["total"] == 2
    names = {item["name"] for item in payload["items"]}
    assert names == {"Mike's HVAC", "Glow Med Spa"}


# ── Audit log ───────────────────────────────────────────────────────────────


async def test_admin_switch_writes_tool_log(
    client: AsyncClient, seed_two_businesses, db: AsyncSession
) -> None:
    await client.get(
        "/api/v1/leads",
        headers={**ADMIN_HEADERS, ACTING_BUSINESS_HEADER: str(BIZ_B)},
    )
    await client.get(
        "/api/v1/leads",
        headers={**ADMIN_HEADERS, ACTING_BUSINESS_HEADER: str(BIZ_B)},
    )

    logs = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "admin_business_switch")))
        .scalars()
        .all()
    )
    assert len(logs) == 2
    for row in logs:
        assert row.business_id == BIZ_B
        assert row.input_json["actor_email"] == "david@avansa.ai"
        assert row.input_json["original_business_id"] == str(BIZ_A)
        assert row.input_json["target_business_id"] == str(BIZ_B)


async def test_admin_with_own_business_id_does_not_log(
    client: AsyncClient, seed_two_businesses, db: AsyncSession
) -> None:
    """Pointing the header at your home business is a no-op for auditing."""
    resp = await client.get(
        "/api/v1/leads",
        headers={**ADMIN_HEADERS, ACTING_BUSINESS_HEADER: str(BIZ_A)},
    )
    assert resp.status_code == 200
    logs = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "admin_business_switch")))
        .scalars()
        .all()
    )
    assert logs == []


async def test_admin_acting_as_nonexistent_business_returns_404(
    client: AsyncClient, seed_two_businesses
) -> None:
    resp = await client.get(
        "/api/v1/leads",
        headers={**ADMIN_HEADERS, ACTING_BUSINESS_HEADER: "ffffffff-ffff-ffff-ffff-ffffffffffff"},
    )
    assert resp.status_code == 404


# ── /me ─────────────────────────────────────────────────────────────────────


async def test_me_returns_platform_admin_flag(client: AsyncClient, seed_two_businesses) -> None:
    resp = await client.get("/api/v1/me", headers=ADMIN_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["platform_admin"] is True
    assert data["email"] == "david@avansa.ai"
    assert data["home_business_id"] == str(BIZ_A)
    assert data["acting_business_id"] == str(BIZ_A)


async def test_me_reflects_acting_business(client: AsyncClient, seed_two_businesses) -> None:
    resp = await client.get(
        "/api/v1/me",
        headers={**ADMIN_HEADERS, ACTING_BUSINESS_HEADER: str(BIZ_B)},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["home_business_id"] == str(BIZ_A)
    assert data["acting_business_id"] == str(BIZ_B)
