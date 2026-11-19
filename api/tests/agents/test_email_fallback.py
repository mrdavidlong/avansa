"""Tests for the owner-alert email fallback (app.services.owner_notifications).

When an escalation text can't reach the owner, the same alert is emailed to
the business's owner logins and recorded on the alert's trace entry. Both
send_sms and send_email are stubbed, so nothing leaves the process.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, Conversation, User
from app.services.email import EmailResult
from app.services.owner_notifications import notify_owner, record_delivery_status
from app.services.sms import SmsResult

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("owner_phone_on_alert_list")]

_ALERT = "Test HVAC: URGENT - Jane has an emergency - flooding. View: https://x/inbox/1"


def _business(**settings_overrides) -> Business:
    settings_json = {"notification_phone": "+12065551234"}
    settings_json.update(settings_overrides)
    return Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json=settings_json,
    )


async def _setup(db: AsyncSession, **settings_overrides) -> tuple[Business, Conversation]:
    """A business with one owner login (owner@hvac.test) and one conversation."""
    business = _business(**settings_overrides)
    conv = Conversation(business_id=business.id, channel="phone", status="open")
    owner = User(business_id=business.id, email="owner@hvac.test", role="owner")
    db.add_all([business, conv, owner])
    await db.flush()
    return business, conv


def _stub_sms(monkeypatch: pytest.MonkeyPatch, status: str = "sent") -> None:
    """send_sms returns `status`; a "sent" text gets a unique sid so it can get callbacks."""
    counter = {"n": 0}

    async def _fake(db, to: str, body: str, *, customer_of=None) -> SmsResult:  # noqa: ANN001
        counter["n"] += 1
        sid = f"SM_{counter['n']}" if status == "sent" else None
        return SmsResult(ok=status in ("sent", "skipped_no_creds"), status=status, sid=sid)

    monkeypatch.setattr("app.services.owner_notifications.send_sms", _fake)


def _stub_email(
    monkeypatch: pytest.MonkeyPatch, status: str = "sent"
) -> list[tuple[list[str], str, str]]:
    """Record (to, subject, text) for each email instead of sending; returns `status`."""
    sent: list[tuple[list[str], str, str]] = []

    async def _fake(to: list[str], subject: str, text: str) -> EmailResult:
        sent.append((to, subject, text))
        return EmailResult(
            status=status,
            id="em_1" if status == "sent" else None,
            error="Resend 500" if status == "error" else None,
        )

    monkeypatch.setattr("app.services.owner_notifications.send_email", _fake)
    return sent


# ── Send-time failures ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("sms_status", "expected_reason"),
    [
        pytest.param("error", "the text couldn't be sent", id="twilio-error"),
        pytest.param("invalid_number", "isn't a valid number", id="bad-alert-phone"),
        pytest.param("opted_out", "opted out of texts", id="alert-phone-replied-stop"),
    ],
)
async def test_escalation_text_failing_at_send_time_is_emailed_to_the_owner(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, sms_status: str, expected_reason: str
) -> None:
    """The escalation text certainly didn't go: the owner gets the same alert by email, with the reason."""
    _stub_sms(monkeypatch, sms_status)
    emails = _stub_email(monkeypatch)
    business, conv = await _setup(db)

    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    assert len(emails) == 1
    to, subject, text = emails[0]
    assert to == ["owner@hvac.test"]
    assert subject == "Test HVAC: a customer needs a callback (alert text didn't reach you)"
    assert text.startswith(_ALERT)
    assert expected_reason in text
    [record] = conv.owner_notifications
    assert (record["status"], record["fallback_channel"], record["fallback_status"]) == (
        sms_status,
        "email",
        "sent",
    )
    assert record["fallback_to"] == ["owner@hvac.test"]


@pytest.mark.parametrize("sms_status", ["sent", "skipped_no_creds"])
async def test_no_email_when_the_text_went_or_sms_is_just_not_configured(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, sms_status: str
) -> None:
    """A sent text needs no fallback, and "SMS not configured" is normal in local dev, not a failure."""
    _stub_sms(monkeypatch, sms_status)
    emails = _stub_email(monkeypatch)
    business, conv = await _setup(db)

    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    assert emails == []
    assert "fallback_status" not in conv.owner_notifications[0]


async def test_a_failed_lead_alert_is_not_emailed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only escalations fall back: a lead text that failed still shows in the dashboard, no email."""
    _stub_sms(monkeypatch, "error")
    emails = _stub_email(monkeypatch)
    business, conv = await _setup(db)

    await notify_owner(db, business, "lead", "New lead", conversation_id=str(conv.id))

    assert emails == []


async def test_escalation_with_no_alert_phone_is_emailed_and_recorded(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No alert phone set at all: the escalation is emailed and the trace says "no_phone"."""
    _stub_sms(monkeypatch)
    emails = _stub_email(monkeypatch)
    business, conv = await _setup(db, notification_phone="")

    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    assert len(emails) == 1
    assert "nobody on your alert list can get texts yet" in emails[0][2]
    [record] = conv.owner_notifications
    assert (record["status"], record["to"], record["fallback_status"]) == ("no_phone", None, "sent")


# ── Failures reported later by Twilio ───────────────────────────


@pytest.mark.parametrize("delivery_status", ["failed", "undelivered"])
async def test_escalation_text_that_never_arrived_is_emailed_once(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, delivery_status: str
) -> None:
    """Twilio accepted the text, then reported it failed (e.g. 30044): one email, even if Twilio retries the callback."""
    _stub_sms(monkeypatch, "sent")
    emails = _stub_email(monkeypatch)
    business, conv = await _setup(db)
    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))
    assert emails == []

    await record_delivery_status(db, "SM_1", delivery_status, "30044")
    await record_delivery_status(db, "SM_1", delivery_status, "30044")

    assert len(emails) == 1
    assert emails[0][2].startswith(_ALERT)
    assert f"the carrier reported it {delivery_status} (error 30044)" in emails[0][2]
    [record] = conv.owner_notifications
    assert (record["delivery_status"], record["fallback_status"]) == (delivery_status, "sent")


async def test_a_delivered_text_needs_no_email(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The carrier confirmed delivery: nothing else is sent."""
    _stub_sms(monkeypatch, "sent")
    emails = _stub_email(monkeypatch)
    business, conv = await _setup(db)
    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    await record_delivery_status(db, "SM_1", "delivered", None)

    assert emails == []


async def test_a_lead_text_that_never_arrived_is_not_emailed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed delivery callback on a lead alert updates the trace but sends no email."""
    _stub_sms(monkeypatch, "sent")
    emails = _stub_email(monkeypatch)
    business, conv = await _setup(db)
    await notify_owner(db, business, "lead", "New lead", conversation_id=str(conv.id))

    await record_delivery_status(db, "SM_1", "failed", "30044")

    assert emails == []
    assert conv.owner_notifications[0]["delivery_status"] == "failed"


# ── Recipients and failures of the email itself ─────────────────


async def test_a_business_with_no_owner_login_records_no_recipient(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No owner user to email: the real sender reports "no_recipient" and that's what the trace shows."""
    _stub_sms(monkeypatch, "error")
    business = _business()
    conv = Conversation(business_id=business.id, channel="phone", status="open")
    db.add_all([business, conv])
    await db.flush()

    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    [record] = conv.owner_notifications
    assert (record["fallback_status"], record["fallback_to"]) == ("no_recipient", [])


async def test_only_this_businesss_owners_are_emailed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Staff logins and another business's owner never get this business's alert (tenant isolation)."""
    _stub_sms(monkeypatch, "error")
    emails = _stub_email(monkeypatch)
    business, conv = await _setup(db)
    other = _business()
    db.add_all(
        [
            other,
            User(business_id=business.id, email="tech@hvac.test", role="staff"),
            User(business_id=business.id, email="partner@hvac.test", role="owner"),
            User(business_id=other.id, email="owner@other.test", role="owner"),
        ]
    )
    await db.flush()

    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    assert sorted(emails[0][0]) == ["owner@hvac.test", "partner@hvac.test"]


async def test_an_email_that_fails_is_recorded_and_never_raised(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resend fails too: notify_owner still returns normally; the trace keeps the SMS result and the email error."""
    _stub_sms(monkeypatch, "error")
    _stub_email(monkeypatch, status="error")
    business, conv = await _setup(db)

    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    [record] = conv.owner_notifications
    assert record["status"] == "error"
    assert (record["fallback_status"], record["fallback_error"]) == ("error", "Resend 500")
