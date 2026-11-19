"""Tests for the Twilio SMS service (app/services/sms.py).

Covers E.164 normalization and the no-creds no-op path. Real Twilio sends
aren't exercised here (no network); the dev no-op keeps call flows working
without Twilio configured. send_sms takes a session because it consults the
opt-out ledger — that gate has its own tests in test_sms_opt_out.py.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import sms as sms_module
from app.services.sms import normalize_e164, send_sms, sms_creds_loaded


def test_normalize_e164_bare_us_number() -> None:
    assert normalize_e164("4255550100") == "+14255550100"


def test_normalize_e164_formatted_us_number() -> None:
    assert normalize_e164("(425) 555-0100") == "+14255550100"


def test_normalize_e164_already_e164() -> None:
    assert normalize_e164("+14255550100") == "+14255550100"


def test_normalize_e164_eleven_digits_with_country() -> None:
    assert normalize_e164("14255550100") == "+14255550100"


def test_normalize_e164_rejects_garbage() -> None:
    assert normalize_e164("not-a-number") is None
    assert normalize_e164("") is None
    assert normalize_e164("12345") is None


@pytest.mark.asyncio
async def test_send_sms_invalid_number_returns_error(db: AsyncSession) -> None:
    result = await send_sms(db, "nope", "hi", customer_of=None)
    assert result.ok is False
    assert result.status == "invalid_number"


def test_sms_creds_loaded_reflects_all_three(monkeypatch: pytest.MonkeyPatch) -> None:
    # False unless all three creds are present; flips to True once they are.
    monkeypatch.setattr(sms_module.settings, "twilio_account_sid", None, raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_auth_token", None, raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_from_number", None, raising=False)
    assert sms_creds_loaded() is False

    monkeypatch.setattr(sms_module.settings, "twilio_account_sid", "AC123", raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_auth_token", "tok", raising=False)
    assert sms_creds_loaded() is False  # still missing from_number

    monkeypatch.setattr(sms_module.settings, "twilio_from_number", "+14255550100", raising=False)
    assert sms_creds_loaded() is True


@pytest.mark.asyncio
async def test_send_sms_no_creds_is_noop(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure creds are unset (default in tests) — send must no-op, not raise.
    monkeypatch.setattr(sms_module.settings, "twilio_account_sid", None, raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_auth_token", None, raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_from_number", None, raising=False)

    result = await send_sms(db, "(425) 555-0100", "Book here: https://example.com", customer_of=None)
    assert result.ok is True
    assert result.status == "skipped_no_creds"
    assert result.sid is None


# ── StatusCallback wiring (backlog #32) ──────────────────────────────────────


class _RecordingTransport(httpx.AsyncBaseTransport):
    """Capture the outbound Twilio POST body instead of hitting the network."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append({"url": str(request.url), "content": request.content.decode("utf-8")})
        return httpx.Response(201, json={"sid": "SM123"})


def _install_recording_httpx(monkeypatch: pytest.MonkeyPatch) -> _RecordingTransport:
    transport = _RecordingTransport()
    original = httpx.AsyncClient

    def _factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(sms_module.httpx, "AsyncClient", _factory)
    return transport


def _set_creds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sms_module.settings, "twilio_account_sid", "AC123", raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_auth_token", "tok", raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_from_number", "+14255550100", raising=False)


@pytest.mark.asyncio
async def test_send_sms_includes_status_callback_when_webhook_url_set(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_creds(monkeypatch)
    monkeypatch.setattr(
        sms_module.settings, "webhook_url", "https://api.avansa.test", raising=False
    )
    transport = _install_recording_httpx(monkeypatch)

    result = await send_sms(db, "(425) 555-0199", "hi", customer_of=None)

    assert result.ok is True
    assert (
        "StatusCallback=https%3A%2F%2Fapi.avansa.test%2Fapi%2Fv1%2Fsms%2Fstatus"
        in (transport.calls[0]["content"])
    )


@pytest.mark.asyncio
async def test_send_sms_omits_status_callback_when_webhook_url_unset(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_creds(monkeypatch)
    monkeypatch.setattr(sms_module.settings, "webhook_url", None, raising=False)
    transport = _install_recording_httpx(monkeypatch)

    result = await send_sms(db, "(425) 555-0199", "hi", customer_of=None)

    assert result.ok is True
    assert "StatusCallback" not in transport.calls[0]["content"]
