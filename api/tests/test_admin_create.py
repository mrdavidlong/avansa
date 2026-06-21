"""Tests for the platform-admin business + owner create flows.

Three concerns:

1. **Authorization** — non-admins get 403, admins succeed.
2. **Behavior** — creating a business merges default settings and audits;
   inviting an owner creates the User row + a ToolLog audit.
3. **Idempotency** — inviting the same email twice returns the existing
   row without re-issuing a Supabase identity.

Supabase admin calls are mocked at the ``SupabaseAdmin`` class level so no
real HTTP is made.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Business, ToolLog, User
from app.services import supabase_admin as supabase_admin_module

BIZ_A = uuid.UUID("22222222-2222-2222-2222-222222222222")
BIZ_B = uuid.UUID("22222222-2222-2222-2222-222222222223")
ADMIN_HEADERS = {"X-Avansa-Dev-Admin": "1"}
OWNER_HEADERS: dict[str, str] = {}


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=BIZ_A,
        name="Mike's HVAC",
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
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture(autouse=True)
def mock_supabase_admin(monkeypatch):
    """Replace SupabaseAdmin.invite_user with a deterministic stub."""

    async def _fake_invite(self, *, email: str, redirect_to: str | None = None):
        return supabase_admin_module.InviteResult(
            user_id=f"sb-{email}",
            email=email,
            invite_url=f"https://example.supabase.co/invite/{email}",
            via_stub=False,
        )

    monkeypatch.setattr(supabase_admin_module.SupabaseAdmin, "invite_user", _fake_invite)


pytestmark = pytest.mark.asyncio


# ── Authorization ──────────────────────────────────────────────────────────


async def test_non_admin_cannot_create_business(
    client: AsyncClient, seed_business: Business
) -> None:
    resp = await client.post(
        "/api/v1/admin/businesses",
        headers=OWNER_HEADERS,
        json={"name": "New Biz", "vertical": "hvac"},
    )
    assert resp.status_code == 403


async def test_non_admin_cannot_invite_owner(client: AsyncClient, seed_business: Business) -> None:
    resp = await client.post(
        f"/api/v1/admin/businesses/{BIZ_A}/owner",
        headers=OWNER_HEADERS,
        json={"email": "owner@example.com"},
    )
    assert resp.status_code == 403


# ── Create business ────────────────────────────────────────────────────────


async def test_admin_creates_business_with_default_settings(
    client: AsyncClient, db: AsyncSession
) -> None:
    resp = await client.post(
        "/api/v1/admin/businesses",
        headers=ADMIN_HEADERS,
        json={
            "name": "Glow Med Spa",
            "vertical": "med_spa",
            "timezone": "America/Los_Angeles",
            "business_phone": "+14255550199",
            "plan": "pilot",
            "settings_json": {"address": "Bellevue, WA"},
        },
    )
    assert resp.status_code == 201
    payload = resp.json()
    assert payload["name"] == "Glow Med Spa"
    assert payload["vertical"] == "med_spa"
    # Caller-supplied key kept:
    assert payload["settings_json"]["address"] == "Bellevue, WA"
    # Defaults merged in (the seed-time `hours` dict).
    assert "hours" in payload["settings_json"]

    # Audit row written.
    biz_id = uuid.UUID(payload["id"])
    audits = (
        (
            await db.execute(
                select(ToolLog).where(
                    ToolLog.business_id == biz_id,
                    ToolLog.tool_name == "admin_business_create",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(audits) == 1


# ── Invite owner ────────────────────────────────────────────────────────────


async def test_admin_invites_owner_creates_user_row(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    resp = await client.post(
        f"/api/v1/admin/businesses/{BIZ_A}/owner",
        headers=ADMIN_HEADERS,
        json={"email": "newowner@example.com"},
    )
    assert resp.status_code == 201
    payload = resp.json()
    assert payload["user"]["email"] == "newowner@example.com"
    assert payload["user"]["role"] == "owner"
    assert payload["invite_url"]
    assert payload["via_stub"] is False

    rows = (
        (
            await db.execute(
                select(User).where(User.business_id == BIZ_A, User.email == "newowner@example.com")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    # auth_provider_id was filled from the mocked Supabase response.
    assert rows[0].auth_provider_id == "sb-newowner@example.com"


async def test_invite_owner_is_idempotent(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    await client.post(
        f"/api/v1/admin/businesses/{BIZ_A}/owner",
        headers=ADMIN_HEADERS,
        json={"email": "owner@example.com"},
    )
    resp = await client.post(
        f"/api/v1/admin/businesses/{BIZ_A}/owner",
        headers=ADMIN_HEADERS,
        json={"email": "owner@example.com"},
    )
    assert resp.status_code == 201

    rows = (
        (
            await db.execute(
                select(User).where(User.business_id == BIZ_A, User.email == "owner@example.com")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1


async def test_invite_owner_404_when_business_missing(client: AsyncClient) -> None:
    resp = await client.post(
        f"/api/v1/admin/businesses/{BIZ_B}/owner",
        headers=ADMIN_HEADERS,
        json={"email": "x@y.com"},
    )
    assert resp.status_code == 404


async def test_invite_owner_400_when_id_malformed(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/admin/businesses/not-a-uuid/owner",
        headers=ADMIN_HEADERS,
        json={"email": "x@y.com"},
    )
    assert resp.status_code == 400
