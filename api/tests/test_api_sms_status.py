"""Endpoint tests for the Twilio delivery-status webhook (POST /api/v1/sms/status).

Covers auth (shares _verify_twilio_signature with /sms/inbound, see
test_api_sms.py for the full signature-check matrix — this file only pins that
the same gate is wired in) and that a status callback updates the matching
owner-alert trace via app.services.owner_notifications.record_delivery_status
(whose own state-machine tests live in tests/agents/test_owner_notifications.py).
"""

from __future__ import annotations

import base64
import hmac
import uuid
from collections.abc import AsyncIterator
from hashlib import sha1

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Business, Conversation, SmsDeliveryReceipt

_WEBHOOK_URL = "https://api.avansa.test"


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


def _sign(url: str, params: dict[str, str], token: str) -> str:
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(token.encode(), data.encode("utf-8"), sha1).digest()
    return base64.b64encode(digest).decode()


async def _seed_alert(db: AsyncSession, sid: str) -> Conversation:
    """A conversation with one owner-alert entry for `sid`, plus its receipt —
    the state notify_owner would have left behind at send time."""
    biz = Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    conv = Conversation(
        business_id=biz.id,
        channel="chat",
        status="open",
        state_json={
            "owner_notifications": [
                {
                    "event": "escalation",
                    "to": "+12065551234",
                    "status": "sent",
                    "sid": sid,
                    "error": None,
                    "sent_at": "2026-09-29T00:00:00+00:00",
                }
            ]
        },
    )
    db.add_all([biz, conv])
    await db.flush()
    db.add(SmsDeliveryReceipt(sid=sid, conversation_id=conv.id))
    await db.flush()
    return conv


@pytest.mark.asyncio
async def test_status_dev_mode_skips_signature_check(client: AsyncClient, db: AsyncSession) -> None:
    conv = await _seed_alert(db, "SM_abc")

    resp = await client.post(
        "/api/v1/sms/status", data={"MessageSid": "SM_abc", "MessageStatus": "delivered"}
    )
    assert resp.status_code == 204
    await db.refresh(conv)
    assert conv.owner_notifications[0]["delivery_status"] == "delivered"


@pytest.mark.asyncio
async def test_status_prod_rejects_missing_signature(client: AsyncClient, db: AsyncSession) -> None:
    from app.core.config import settings as app_settings

    conv = await _seed_alert(db, "SM_abc")
    orig_env, orig_token = app_settings.env, app_settings.twilio_auth_token
    app_settings.env = "prod"  # type: ignore[assignment]
    app_settings.twilio_auth_token = "test-auth-token"
    try:
        resp = await client.post(
            "/api/v1/sms/status", data={"MessageSid": "SM_abc", "MessageStatus": "delivered"}
        )
    finally:
        app_settings.env = orig_env  # type: ignore[assignment]
        app_settings.twilio_auth_token = orig_token
    assert resp.status_code == 401
    await db.refresh(conv)
    assert "delivery_status" not in conv.owner_notifications[0]


@pytest.mark.asyncio
async def test_status_prod_accepts_valid_signature(client: AsyncClient, db: AsyncSession) -> None:
    from app.core.config import settings as app_settings

    conv = await _seed_alert(db, "SM_abc")
    orig_env, orig_token, orig_webhook = (
        app_settings.env,
        app_settings.twilio_auth_token,
        app_settings.webhook_url,
    )
    app_settings.env = "prod"  # type: ignore[assignment]
    app_settings.twilio_auth_token = "test-auth-token"
    app_settings.webhook_url = _WEBHOOK_URL
    params = {"MessageSid": "SM_abc", "MessageStatus": "delivered"}
    signature = _sign(f"{_WEBHOOK_URL}/api/v1/sms/status", params, "test-auth-token")
    try:
        resp = await client.post(
            "/api/v1/sms/status", data=params, headers={"X-Twilio-Signature": signature}
        )
    finally:
        app_settings.env = orig_env  # type: ignore[assignment]
        app_settings.twilio_auth_token = orig_token
        app_settings.webhook_url = orig_webhook
    assert resp.status_code == 204
    await db.refresh(conv)
    assert conv.owner_notifications[0]["delivery_status"] == "delivered"


@pytest.mark.asyncio
async def test_status_unknown_sid_is_a_204_noop(client: AsyncClient, db: AsyncSession) -> None:
    # A customer-facing SMS (booking link, etc.) has no SmsDeliveryReceipt row —
    # its callback must not error, just be ignored.
    resp = await client.post(
        "/api/v1/sms/status", data={"MessageSid": "SM_unrelated", "MessageStatus": "delivered"}
    )
    assert resp.status_code == 204


@pytest.mark.asyncio
async def test_status_passes_error_code_through(client: AsyncClient, db: AsyncSession) -> None:
    conv = await _seed_alert(db, "SM_abc")

    resp = await client.post(
        "/api/v1/sms/status",
        data={"MessageSid": "SM_abc", "MessageStatus": "undelivered", "ErrorCode": "30044"},
    )
    assert resp.status_code == 204
    await db.refresh(conv)
    assert conv.owner_notifications[0]["delivery_error_code"] == "30044"
