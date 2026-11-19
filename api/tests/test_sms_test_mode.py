"""Tests for SMS test mode: customer texts held back while an owner is testing.

Businesses text customers by default. While an owner has test mode on
(settings_json.sms_test_mode is exactly True), `send_sms(customer_of=business)`
must not text a customer, except numbers on the business's Team & alerts list.
Texts to the team (`customer_of=None`) are never held back. Runs without
Twilio creds, so a text that clears the guard comes back "skipped_no_creds".
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ALL_SENDING_NUMBERS,
    AlertRecipient,
    Business,
    SmsOptOut,
    business_sms_test_mode,
)
from app.services import sms as sms_module
from app.services.sms import send_sms

CUSTOMER_NUMBER = "+14255550123"
TEAM_NUMBER_E164 = "+14255550100"
TEAM_NUMBER_AS_SAVED = "(425) 555-0100"  # how an owner might type it in Settings


@pytest.fixture(autouse=True)
def _no_twilio_creds(monkeypatch: pytest.MonkeyPatch) -> None:
    """No creds, so a text that clears every guard is a logged no-op, never a real send."""
    monkeypatch.setattr(sms_module.settings, "twilio_account_sid", None, raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_auth_token", None, raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_from_number", None, raising=False)


async def _business(db: AsyncSession, settings_json: dict[str, Any] | None = None) -> Business:
    """A business with one person on its Team & alerts list, at TEAM_NUMBER_AS_SAVED."""
    business = Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        vertical="hvac",
        plan="pilot",
        settings_json=settings_json or {},
    )
    db.add(business)
    await db.flush()
    db.add(AlertRecipient(business_id=business.id, name="Owner", phone=TEAM_NUMBER_AS_SAVED))
    await db.flush()
    return business


@pytest.mark.parametrize(
    ("settings_json", "expected"),
    [
        pytest.param({}, False, id="key-missing-means-live"),
        pytest.param({"sms_test_mode": False}, False, id="explicit-false-is-live"),
        pytest.param({"sms_test_mode": True}, True, id="explicit-true-is-test-mode"),
        pytest.param({"sms_test_mode": "true"}, False, id="string-true-is-not-a-switch-on"),
    ],
)
def test_business_sms_test_mode_reads_settings(settings_json: dict[str, Any], expected: bool) -> None:
    """Test mode is off unless settings_json.sms_test_mode is exactly True."""
    business = Business(name="B", vertical="hvac", plan="pilot", settings_json=settings_json)
    assert business_sms_test_mode(business) is expected


def test_business_sms_test_mode_without_a_business() -> None:
    """No business at all counts as test mode, so an unknown sender never texts a customer."""
    assert business_sms_test_mode(None) is True


async def test_customer_text_by_default_goes_through(db: AsyncSession) -> None:
    """A business that never touched the setting texts its customers: the guard lets it through."""
    business = await _business(db)
    result = await send_sms(db, CUSTOMER_NUMBER, "hi", customer_of=business)
    assert result.status == "skipped_no_creds"


async def test_customer_text_in_test_mode_is_suppressed(db: AsyncSession) -> None:
    """Test mode on, customer's number not on the team list: held back, not sent."""
    business = await _business(db, {"sms_test_mode": True})
    result = await send_sms(db, CUSTOMER_NUMBER, "hi", customer_of=business)
    assert result.ok is False
    assert result.status == "suppressed_test_mode"


async def test_customer_text_to_a_team_number_goes_through_in_test_mode(db: AsyncSession) -> None:
    """Test mode on, but the number matches a team member saved in another format: it clears the guard."""
    business = await _business(db, {"sms_test_mode": True})
    result = await send_sms(db, TEAM_NUMBER_E164, "hi", customer_of=business)
    assert result.status == "skipped_no_creds"


async def test_customer_text_when_switched_off_goes_through(db: AsyncSession) -> None:
    """Test mode explicitly off (sms_test_mode=False): a customer's number clears the guard."""
    business = await _business(db, {"sms_test_mode": False})
    result = await send_sms(db, CUSTOMER_NUMBER, "hi", customer_of=business)
    assert result.status == "skipped_no_creds"


async def test_team_text_is_never_held_back(db: AsyncSession) -> None:
    """customer_of=None (an alert or transfer heads-up) isn't subject to test mode."""
    await _business(db, {"sms_test_mode": True})
    result = await send_sms(db, CUSTOMER_NUMBER, "alert", customer_of=None)
    assert result.status == "skipped_no_creds"


async def test_another_business_team_number_does_not_count(db: AsyncSession) -> None:
    """A number on business B's team list doesn't unlock business A's customer texts."""
    business_a = await _business(db, {"sms_test_mode": True})
    business_b = await _business(db, {"sms_test_mode": True})
    db.add(AlertRecipient(business_id=business_b.id, name="B tech", phone=CUSTOMER_NUMBER))
    await db.flush()
    result = await send_sms(db, CUSTOMER_NUMBER, "hi", customer_of=business_a)
    assert result.status == "suppressed_test_mode"


async def test_opt_out_wins_over_test_mode(db: AsyncSession) -> None:
    """A team number that sent STOP is reported as opted_out, not as a test-mode hold."""
    business = await _business(db, {"sms_test_mode": True})
    db.add(SmsOptOut(phone=TEAM_NUMBER_E164, from_number=ALL_SENDING_NUMBERS))
    await db.flush()
    result = await send_sms(db, TEAM_NUMBER_E164, "hi", customer_of=business)
    assert result.status == "opted_out"
