"""Endpoint tests for /api/v1/integrations — focus on OAuth revocation
on disconnect, since that's a Google verification requirement (Limited
Use Disclosure) and the bug that surfaced on the live consent screen.

Runs against in-memory SQLite + the dev-auth fallback user, same pattern
as test_api_leads.py.

Run:  cd api && make test
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import integrations as integrations_mod
from app.core.database import get_db
from app.main import app
from app.models import Business, Integration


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
async def seed_integration(db: AsyncSession, seed_business: Business) -> Integration:
    integ = Integration(
        business_id=seed_business.id,
        provider="google_calendar",
        access_token="ya29.fake_access_token",
        refresh_token="1//fake_refresh_token",
    )
    db.add(integ)
    await db.flush()
    return integ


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


class _RecordingTransport(httpx.AsyncBaseTransport):
    """Capture every outbound httpx call and return a scripted response.

    Lets us assert that disconnect actually POSTed to Google's revoke
    endpoint with the right token, without spinning up a real server.
    """

    def __init__(self, status_code: int = 200, body: str = "") -> None:
        self.status_code = status_code
        self.body = body
        self.calls: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append({
            "method": request.method,
            "url": str(request.url),
            "content": request.content.decode("utf-8") if request.content else "",
        })
        return httpx.Response(self.status_code, text=self.body)


def _install_recording_httpx(
    monkeypatch: pytest.MonkeyPatch, status_code: int = 200, body: str = ""
) -> _RecordingTransport:
    """Monkeypatch httpx.AsyncClient inside the integrations module to use a
    transport that records calls and returns a scripted response. Returns the
    transport so the test can inspect calls afterward."""
    transport = _RecordingTransport(status_code=status_code, body=body)
    original = httpx.AsyncClient

    def _factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(integrations_mod.httpx, "AsyncClient", _factory)
    return transport


async def test_disconnect_revokes_oauth_grant_at_google(
    client: AsyncClient,
    db: AsyncSession,
    seed_integration: Integration,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fix for the verification-blocker bug — disconnect must call
    Google's revoke endpoint, not just nuke the local row. Without this the
    customer's Disconnect click leaves Avansa visible in
    myaccount.google.com/permissions, which fails Google's Limited Use
    review.
    """
    transport = _install_recording_httpx(monkeypatch, status_code=200)

    resp = await client.delete("/api/v1/integrations/google")
    assert resp.status_code == 204

    # Exactly one outbound HTTP call: the revoke. The integration had no
    # push_config_json so _stop_gcal_push doesn't fire here.
    assert len(transport.calls) == 1, transport.calls
    call = transport.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://oauth2.googleapis.com/revoke"
    # The refresh token is preferred over the access token (revoking the
    # refresh cascades to every derived access token per Google docs).
    assert "token=1%2F%2Ffake_refresh_token" in call["content"]

    # Local row is gone too.
    remaining = await db.scalar(
        select(Integration).where(Integration.id == seed_integration.id)
    )
    assert remaining is None


async def test_disconnect_succeeds_even_if_google_rejects_revoke(
    client: AsyncClient,
    db: AsyncSession,
    seed_integration: Integration,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the token was already revoked or expired, Google returns
    400 invalid_token. We treat that as success because the end-state
    (token no longer usable) is what we wanted. Disconnect must complete
    so the customer isn't stuck with a row they can't delete."""
    _install_recording_httpx(
        monkeypatch, status_code=400, body='{"error": "invalid_token"}'
    )

    resp = await client.delete("/api/v1/integrations/google")
    assert resp.status_code == 204

    remaining = await db.scalar(
        select(Integration).where(Integration.id == seed_integration.id)
    )
    assert remaining is None


async def test_disconnect_succeeds_even_if_google_unreachable(
    client: AsyncClient,
    db: AsyncSession,
    seed_integration: Integration,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Network failure to oauth2.googleapis.com must not block the local
    disconnect — the customer's intent is satisfied locally regardless,
    and forcing a retry on every Google blip would be worse UX than a
    stale row in the user's Google permissions page that they can clean
    up manually."""

    class _DeadTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("revoke endpoint unreachable")

    original = httpx.AsyncClient

    def _factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = _DeadTransport()
        return original(*args, **kwargs)

    monkeypatch.setattr(integrations_mod.httpx, "AsyncClient", _factory)

    resp = await client.delete("/api/v1/integrations/google")
    assert resp.status_code == 204

    remaining = await db.scalar(
        select(Integration).where(Integration.id == seed_integration.id)
    )
    assert remaining is None


async def test_disconnect_404_when_not_connected(
    client: AsyncClient,
    seed_business: Business,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No integration row, no revoke call — just a clean 404. Regression
    guard so the new revoke code path doesn't accidentally fire for users
    who never connected."""
    transport = _install_recording_httpx(monkeypatch)

    resp = await client.delete("/api/v1/integrations/google")
    assert resp.status_code == 404
    assert transport.calls == []
