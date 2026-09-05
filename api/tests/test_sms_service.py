"""Tests for the Twilio SMS service (app/services/sms.py).

Covers E.164 normalization and the no-creds no-op path. Real Twilio sends
aren't exercised here (no network); the dev no-op keeps call flows working
without Twilio configured. send_sms takes a session because it consults the
opt-out ledger — that gate has its own tests in test_sms_opt_out.py.
"""

from __future__ import annotations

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
    result = await send_sms(db, "nope", "hi")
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

    result = await send_sms(db, "(425) 555-0100", "Book here: https://example.com")
    assert result.ok is True
    assert result.status == "skipped_no_creds"
    assert result.sid is None
