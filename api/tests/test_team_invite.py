"""Tests for owner-managed team users.

Confirms:

* Any signed-in user can list the team for their business (tenant-isolated).
* Owners can invite users; staff cannot.
* Inviting the same email twice is idempotent.
* Owners can delete other users but not themselves.

Supabase admin calls are mocked.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import Business, User
from app.services import supabase_admin as supabase_admin_module

BIZ_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
OWNER_HEADERS: dict[str, str] = {}  # dev fallback returns the owner of BIZ_ID
# Dev fallback ids — see api/app/core/auth.py
DEV_OWNER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


@pytest_asyncio.fixture
async def seed_business_and_owner(db: AsyncSession) -> Business:
    biz = Business(
        id=BIZ_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    # The dev fallback returns an AuthUser with this id; the require_owner
    # check only inspects ``role``, not the DB. But other tests check DB
    # rows, so seed one for the owner anyway.
    db.add(
        User(
            id=DEV_OWNER_ID,
            business_id=BIZ_ID,
            email="mike@mikeshvac.example.com",
            role="owner",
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


@pytest.fixture(autouse=True)
def mock_supabase_admin(monkeypatch):
    async def _fake_invite(self, *, email: str, redirect_to: str | None = None):
        return supabase_admin_module.InviteResult(
            user_id=f"sb-{email}",
            email=email,
            invite_url=f"https://example.supabase.co/invite/{email}",
            via_stub=False,
        )

    monkeypatch.setattr(supabase_admin_module.SupabaseAdmin, "invite_user", _fake_invite)


pytestmark = pytest.mark.asyncio


# ── List ──────────────────────────────────────────────────────────────────


async def test_owner_lists_only_own_business_users(
    client: AsyncClient, seed_business_and_owner: Business, db: AsyncSession
) -> None:
    other_biz_id = uuid.UUID("22222222-2222-2222-2222-222222222223")
    db.add(
        Business(
            id=other_biz_id,
            name="Other",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="pilot",
        )
    )
    db.add(User(business_id=other_biz_id, email="other@example.com", role="owner"))
    await db.flush()

    resp = await client.get("/api/v1/team/users", headers=OWNER_HEADERS)
    assert resp.status_code == 200
    emails = [u["email"] for u in resp.json()]
    assert "mike@mikeshvac.example.com" in emails
    assert "other@example.com" not in emails


# ── Invite ─────────────────────────────────────────────────────────────────


async def test_owner_invites_staff(
    client: AsyncClient, seed_business_and_owner: Business, db: AsyncSession
) -> None:
    resp = await client.post(
        "/api/v1/team/users/invite",
        headers=OWNER_HEADERS,
        json={"email": "tech@mikeshvac.example.com", "role": "staff"},
    )
    assert resp.status_code == 201
    payload = resp.json()
    assert payload["user"]["role"] == "staff"
    assert payload["user"]["business_id"] == str(BIZ_ID)
    assert payload["invite_url"]

    row = (
        await db.execute(
            select(User).where(
                User.business_id == BIZ_ID,
                User.email == "tech@mikeshvac.example.com",
            )
        )
    ).scalar_one()
    assert row.auth_provider_id == "sb-tech@mikeshvac.example.com"


async def test_staff_cannot_invite(
    client: AsyncClient, seed_business_and_owner: Business, db: AsyncSession
) -> None:
    """A signed-in staff user (not owner) is rejected by require_owner."""

    async def _staff_user() -> AuthUser:
        return AuthUser(
            id=uuid.uuid4(),
            email="tech@mikeshvac.example.com",
            business_id=BIZ_ID,
            role="staff",
        )

    app.dependency_overrides[get_current_user] = _staff_user
    try:
        resp = await client.post(
            "/api/v1/team/users/invite",
            headers=OWNER_HEADERS,
            json={"email": "newtech@mikeshvac.example.com", "role": "staff"},
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert resp.status_code == 403

    # No user row was created for the rejected invite.
    rows = (
        (await db.execute(select(User).where(User.email == "newtech@mikeshvac.example.com")))
        .scalars()
        .all()
    )
    assert rows == []


async def test_invite_is_idempotent_per_business(
    client: AsyncClient, seed_business_and_owner: Business, db: AsyncSession
) -> None:
    for i in range(2):
        resp = await client.post(
            "/api/v1/team/users/invite",
            headers=OWNER_HEADERS,
            json={"email": "tech@mikeshvac.example.com", "role": "staff"},
        )
        assert resp.status_code == 201
        # First call issues the invite; the second is a no-op that flags the
        # existing membership so the UI can say "already a member".
        assert resp.json()["already_member"] is (i == 1)

    rows = (
        (
            await db.execute(
                select(User).where(
                    User.business_id == BIZ_ID,
                    User.email == "tech@mikeshvac.example.com",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1


# ── Delete ────────────────────────────────────────────────────────────────


async def test_owner_cannot_delete_self(
    client: AsyncClient, seed_business_and_owner: Business
) -> None:
    resp = await client.delete(f"/api/v1/team/users/{DEV_OWNER_ID}", headers=OWNER_HEADERS)
    assert resp.status_code == 400
    assert "yourself" in resp.json()["detail"].lower()


async def test_owner_deletes_other_user(
    client: AsyncClient, seed_business_and_owner: Business, db: AsyncSession
) -> None:
    other = User(business_id=BIZ_ID, email="tech@mikeshvac.example.com", role="staff")
    db.add(other)
    await db.flush()
    other_id = other.id

    resp = await client.delete(f"/api/v1/team/users/{other_id}", headers=OWNER_HEADERS)
    assert resp.status_code == 204

    rows = (await db.execute(select(User).where(User.id == other_id))).scalars().all()
    assert rows == []


async def test_owner_cannot_delete_user_from_other_business(
    client: AsyncClient, seed_business_and_owner: Business, db: AsyncSession
) -> None:
    other_biz_id = uuid.UUID("22222222-2222-2222-2222-222222222223")
    db.add(
        Business(
            id=other_biz_id,
            name="Other",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="pilot",
        )
    )
    other = User(business_id=other_biz_id, email="x@other.com", role="owner")
    db.add(other)
    await db.flush()

    resp = await client.delete(f"/api/v1/team/users/{other.id}", headers=OWNER_HEADERS)
    # 404, not 403 — we hide the existence of cross-tenant rows.
    assert resp.status_code == 404
