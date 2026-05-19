"""Tests for Supabase JWT verification + DB-fallback membership resolution.

Covers the four important paths in ``app.core.auth``:

1. JWT carries explicit ``business_id`` / ``role`` claims → AuthUser populated
   from the JWT, no DB hit.
2. JWT lacks custom claims, but a ``users`` row exists with matching
   ``auth_provider_id`` → DB resolves membership.
3. JWT lacks custom claims; ``users`` row matched by email instead →
   ``auth_provider_id`` is back-filled.
4. JWT lacks custom claims and no matching user → 401.

Also covers signature failures (wrong keypair, malformed claims) and the
dev fallback. JWTs are signed with an in-memory ES256 keypair; the auth
module's JWKS client is monkeypatched to return that keypair's public key
so we don't hit the network.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auth as auth_module
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Business, Lead, User

BIZ_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
SUPABASE_USER_ID = uuid.UUID("99999999-9999-4999-9999-999999999901")
USER_EMAIL = "demo@mikeshvac.example.com"


@pytest.fixture(scope="session")
def signing_keypair() -> EllipticCurvePrivateKey:
    """One ES256 (P-256) keypair shared by all tests in this module."""
    return ec.generate_private_key(ec.SECP256R1())


def make_jwt(claims: dict, private_key: EllipticCurvePrivateKey) -> str:
    payload = {"aud": "authenticated", **claims}
    return jwt.encode(payload, private_key, algorithm="ES256")


@pytest.fixture(autouse=True)
def stub_jwks(monkeypatch, signing_keypair):
    """Bypass the live JWKS fetch — return our test public key for any JWT.

    PyJWKClient normally fetches https://<project>/auth/v1/.well-known/jwks.json
    and selects the key by `kid`. In tests we don't care about key rotation,
    so any incoming token resolves to the same in-memory public key.
    """
    monkeypatch.setattr(settings, "supabase_url", "https://test.supabase.co")
    monkeypatch.setattr(auth_module, "_jwks_client", None)

    class _StubKey:
        key = signing_keypair.public_key()

    def _fake_get_signing_key_from_jwt(self, token):  # noqa: ARG001
        return _StubKey()

    monkeypatch.setattr(
        "jwt.PyJWKClient.get_signing_key_from_jwt",
        _fake_get_signing_key_from_jwt,
    )
    yield


@pytest_asyncio.fixture
async def seeded_business(db: AsyncSession) -> Business:
    biz = Business(
        id=BIZ_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    # One lead so authorized requests have something to return.
    db.add(Lead(business_id=BIZ_ID, stage="qualified", source="vapi_inbound"))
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


# ── Fast path: JWT carries explicit custom claims ───────────────────────────


async def test_jwt_with_full_claims_authenticates(
    client: AsyncClient, seeded_business, signing_keypair
) -> None:
    """JWT with business_id + role claims → request succeeds, no DB user row
    required."""
    token = make_jwt(
        {
            "sub": str(SUPABASE_USER_ID),
            "email": USER_EMAIL,
            "business_id": str(BIZ_ID),
            "role": "owner",
        },
        signing_keypair,
    )
    resp = await client.get(
        "/api/v1/leads", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert len(resp.json()) == 1


# ── Fallback path: DB lookup by auth_provider_id ─────────────────────────────


async def test_jwt_without_claims_resolves_by_auth_provider_id(
    client: AsyncClient, db: AsyncSession, seeded_business, signing_keypair
) -> None:
    db.add(
        User(
            business_id=BIZ_ID,
            email=USER_EMAIL,
            role="owner",
            auth_provider_id=str(SUPABASE_USER_ID),
        )
    )
    await db.flush()

    token = make_jwt(
        {"sub": str(SUPABASE_USER_ID), "email": USER_EMAIL}, signing_keypair
    )
    resp = await client.get(
        "/api/v1/leads", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200


# ── Fallback path: DB lookup by email, back-fills auth_provider_id ───────────


async def test_jwt_without_claims_falls_back_to_email_and_backfills(
    client: AsyncClient, db: AsyncSession, seeded_business, signing_keypair
) -> None:
    """First login: row was seeded with auth_provider_id=None. Auth resolves
    by email and persists the Supabase UUID for next time."""
    user = User(
        business_id=BIZ_ID,
        email=USER_EMAIL,
        role="owner",
        auth_provider_id=None,
    )
    db.add(user)
    await db.flush()

    token = make_jwt(
        {"sub": str(SUPABASE_USER_ID), "email": USER_EMAIL}, signing_keypair
    )
    resp = await client.get(
        "/api/v1/leads", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200

    refreshed = (
        await db.execute(select(User).where(User.email == USER_EMAIL))
    ).scalar_one()
    assert refreshed.auth_provider_id == str(SUPABASE_USER_ID)


# ── Unauthorized: JWT valid but no business membership ──────────────────────


async def test_jwt_with_no_matching_user_is_unauthorized(
    client: AsyncClient, seeded_business, signing_keypair
) -> None:
    """JWT signature is valid, but no users row exists for this email/sub.
    Must 401 — never silently grant access."""
    token = make_jwt(
        {"sub": str(SUPABASE_USER_ID), "email": "ghost@nowhere.example.com"},
        signing_keypair,
    )
    resp = await client.get(
        "/api/v1/leads", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 401


# ── Malformed tokens / claims ───────────────────────────────────────────────


async def test_bad_signature_rejected(client: AsyncClient, seeded_business) -> None:
    """Token signed with a different ES256 keypair must 401."""
    rogue_key = ec.generate_private_key(ec.SECP256R1())
    token = jwt.encode(
        {"aud": "authenticated", "sub": str(SUPABASE_USER_ID), "email": USER_EMAIL},
        rogue_key,
        algorithm="ES256",
    )
    resp = await client.get(
        "/api/v1/leads", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 401


async def test_invalid_business_id_claim_rejected(
    client: AsyncClient, seeded_business, signing_keypair
) -> None:
    token = make_jwt(
        {
            "sub": str(SUPABASE_USER_ID),
            "email": USER_EMAIL,
            "business_id": "not-a-uuid",
            "role": "owner",
        },
        signing_keypair,
    )
    resp = await client.get(
        "/api/v1/leads", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 401


# ── Dev fallback still works ────────────────────────────────────────────────


async def test_dev_fallback_works_without_auth_header(
    client: AsyncClient, seeded_business
) -> None:
    """In dev with no Authorization header, the hardcoded dev user is returned
    and the request succeeds (matches the seed business_id)."""
    resp = await client.get("/api/v1/leads")
    assert resp.status_code == 200
