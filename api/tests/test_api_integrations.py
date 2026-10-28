"""Endpoint tests for /api/v1/integrations — focus on OAuth revocation
on disconnect, since that's a Google verification requirement (Limited
Use Disclosure) and the bug that surfaced on the live consent screen.

Runs against in-memory SQLite + the dev-auth fallback user, same pattern
as test_api_leads.py.

Run:  cd api && make test
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Callable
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


# ── Connect: signed OAuth state (BACKLOG #40) ────────────────────

# The dev-auth fallback user's business (see CLAUDE.md "Dev auth fallback").
_DEV_BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
_OTHER_BUSINESS_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
# What Google's token endpoint returns for a successful code exchange.
_TOKEN_RESPONSE = (
    '{"access_token": "ya29.new_access", "refresh_token": "1//new_refresh", "expires_in": 3600}'
)


@pytest.fixture
def google_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend Google OAuth is configured, with push subscriptions off so the
    callback doesn't try to call Google's watch API."""
    monkeypatch.setattr(integrations_mod.settings, "google_client_id", "test-client-id")
    monkeypatch.setattr(integrations_mod.settings, "google_client_secret", "test-client-secret")
    monkeypatch.setattr(integrations_mod.settings, "webhook_url", None)


async def _integrations_for(db: AsyncSession, business_id: uuid.UUID) -> list[Integration]:
    rows = await db.scalars(select(Integration).where(Integration.business_id == business_id))
    return list(rows)


async def test_auth_url_state_is_signed_for_users_business(
    client: AsyncClient, google_configured: None
) -> None:
    """GET /google/auth-url: the consent URL's `state` is not the bare business
    ID, and it verifies back to the signed-in user's business."""
    resp = await client.get("/api/v1/integrations/google/auth-url")
    assert resp.status_code == 200
    state = httpx.URL(resp.json()["url"]).params["state"]

    assert state != str(_DEV_BUSINESS_ID)
    assert integrations_mod._verify_oauth_state(state) == _DEV_BUSINESS_ID


async def test_callback_with_signed_state_saves_tokens_and_redirects(
    client: AsyncClient,
    db: AsyncSession,
    seed_business: Business,
    google_configured: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Happy path: a state issued by /auth-url → the code is exchanged at
    Google, the tokens are saved on that business's integration, and the
    browser is sent back to the dashboard's settings page."""
    transport = _install_recording_httpx(monkeypatch, status_code=200, body=_TOKEN_RESPONSE)
    state = integrations_mod._sign_oauth_state(seed_business.id)

    resp = await client.get(
        "/api/v1/integrations/google/callback", params={"code": "auth-code", "state": state}
    )

    assert resp.status_code == 307
    assert resp.headers["location"].endswith("/settings?tab=availability&connected=1")
    assert [c["url"] for c in transport.calls] == [integrations_mod._GOOGLE_TOKEN_URI]
    saved = await _integrations_for(db, seed_business.id)
    assert len(saved) == 1
    assert saved[0].access_token == "ya29.new_access"
    assert saved[0].refresh_token == "1//new_refresh"


def _tampered_state() -> str:
    """A genuinely signed state with the business ID swapped for another one."""
    _, expiry, signature = integrations_mod._sign_oauth_state(_DEV_BUSINESS_ID).split(".")
    return f"{_OTHER_BUSINESS_ID}.{expiry}.{signature}"


def _expired_state() -> str:
    """A correctly signed state issued long enough ago that it has expired."""
    issued = time.time() - integrations_mod._STATE_TTL_SECONDS - 60
    return integrations_mod._sign_oauth_state(_OTHER_BUSINESS_ID, now=issued)


@pytest.mark.parametrize(
    "make_state",
    [
        pytest.param(lambda: str(_OTHER_BUSINESS_ID), id="forged-bare-business-id"),
        pytest.param(_tampered_state, id="tampered-business-id"),
        pytest.param(_expired_state, id="expired"),
        pytest.param(lambda: "not-a-state", id="garbage"),
        pytest.param(lambda: "", id="empty"),
        pytest.param(lambda: "a.b.c.d", id="too-many-parts"),
    ],
)
async def test_callback_rejects_unverified_state(
    make_state: Callable[[], str],
    client: AsyncClient,
    db: AsyncSession,
    google_configured: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any state the server didn't sign (or that expired) → 400, Google's token
    endpoint is never called, and no integration is written for any business.
    Regression for BACKLOG #40: the callback used to accept a bare business ID
    as `state`, so anyone could attach their own Google account to another
    business ("forged-bare-business-id")."""
    db.add(
        Business(
            id=_OTHER_BUSINESS_ID,
            name="Other Biz",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    await db.flush()
    transport = _install_recording_httpx(monkeypatch, status_code=200, body=_TOKEN_RESPONSE)

    resp = await client.get(
        "/api/v1/integrations/google/callback",
        params={"code": "attacker-code", "state": make_state()},
    )

    assert resp.status_code == 400
    assert transport.calls == []
    assert await _integrations_for(db, _OTHER_BUSINESS_ID) == []
