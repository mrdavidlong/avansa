"""Tests for POST /api/v1/admin/businesses/{id}/release-phone — taking a business's AI line away.

The release logic itself is covered in test_phone_numbers.py; these pin the
admin endpoint: who may call it, the audit row, and how failures map to HTTP.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Business, ToolLog

BIZ = uuid.UUID("22222222-2222-2222-2222-222222222222")
ADMIN_HEADERS = {"X-Avansa-Dev-Admin": "1"}
TWILIO_NUMBER_URL = (
    "https://api.twilio.com/2010-04-01/Accounts/ACtest/IncomingPhoneNumbers/PN1.json"
)
VAPI_NUMBER_URL = "https://api.vapi.ai/phone-number/vapi-1"
LINE = {
    "vapi_phone_number": "+14255550111",
    "vapi_phone_number_id": "vapi-1",
    "twilio_phone_number_sid": "PN1",
}


@pytest_asyncio.fixture
async def business(db: AsyncSession) -> Business:
    biz = Business(
        id=BIZ,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="pilot",
        settings_json={**LINE, "vapi_assistant_id": "asst-1"},
    )
    db.add(biz)
    await db.flush()
    return biz


@pytest_asyncio.fixture
async def client(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    monkeypatch.setattr(settings, "twilio_account_sid", "ACtest")
    monkeypatch.setattr(settings, "twilio_auth_token", "tw-token")
    monkeypatch.setattr(settings, "vapi_api_key", "vapi-key")

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)


@respx.mock
async def test_admin_release_frees_the_line_and_audits(
    client: AsyncClient, business: Business, db: AsyncSession
) -> None:
    """Admin releases a business's line: Vapi + Twilio deletes go out, the number is cleared
    (assistant kept, so web chat keeps working), and an admin_phone_release row records who."""
    vapi = respx.delete(VAPI_NUMBER_URL).mock(return_value=httpx.Response(200, json={}))
    twilio = respx.delete(TWILIO_NUMBER_URL).mock(return_value=httpx.Response(204))

    resp = await client.post(f"/api/v1/admin/businesses/{BIZ}/release-phone", headers=ADMIN_HEADERS)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"released_number": "+14255550111"}
    assert vapi.called and twilio.called
    await db.refresh(business)
    assert business.settings_json == {"vapi_assistant_id": "asst-1"}
    audit = (
        await db.execute(select(ToolLog).where(ToolLog.tool_name == "admin_phone_release"))
    ).scalar_one()
    assert audit.output_json == {"released_number": "+14255550111"}


async def test_admin_release_without_a_line_is_a_no_op(
    client: AsyncClient, business: Business, db: AsyncSession
) -> None:
    """Second click after a release: 200 with released_number null, no provider calls, no audit row."""
    business.settings_json = {"vapi_assistant_id": "asst-1"}
    await db.flush()

    resp = await client.post(f"/api/v1/admin/businesses/{BIZ}/release-phone", headers=ADMIN_HEADERS)

    assert resp.status_code == 200
    assert resp.json() == {"released_number": None}
    assert (await db.execute(select(ToolLog))).first() is None


async def test_non_admin_cannot_release(client: AsyncClient, business: Business) -> None:
    """An owner (no dev-admin header) gets 403 and the line is untouched."""
    resp = await client.post(f"/api/v1/admin/businesses/{BIZ}/release-phone")

    assert resp.status_code == 403
    assert business.settings_json["vapi_phone_number"] == "+14255550111"


async def test_release_unknown_business_404(client: AsyncClient, business: Business) -> None:
    """A business id that doesn't exist: 404."""
    resp = await client.post(
        f"/api/v1/admin/businesses/{uuid.uuid4()}/release-phone", headers=ADMIN_HEADERS
    )

    assert resp.status_code == 404


@respx.mock
async def test_release_502_when_twilio_refuses(client: AsyncClient, business: Business) -> None:
    """Twilio fails the release: 502 naming Twilio, and the number stays on the business for a retry."""
    respx.delete(VAPI_NUMBER_URL).mock(return_value=httpx.Response(200, json={}))
    respx.delete(TWILIO_NUMBER_URL).mock(return_value=httpx.Response(500, text="Twilio is down"))

    resp = await client.post(f"/api/v1/admin/businesses/{BIZ}/release-phone", headers=ADMIN_HEADERS)

    assert resp.status_code == 502
    assert resp.json()["detail"].startswith("Twilio error 500")
    assert business.settings_json["twilio_phone_number_sid"] == "PN1"
