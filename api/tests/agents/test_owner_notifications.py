"""Tests for real-time owner SMS alerts (app.services.owner_notifications).

Covers the three hook points — handoff_to_human (escalation), create_lead
(lead), create_booking (booking) — plus the underlying gating: no alert
without an owner phone on file, and no alert when the owner has opted out
of that specific event — and the per-conversation trace of each attempted
alert (state_json["owner_notifications"]). send_sms itself is stubbed so these
tests never hit the network (same convention as test_send_booking_link.py).
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.booking_tools import create_booking
from app.agents.tools.lead_tools import create_lead
from app.agents.tools.messaging import handoff_to_human
from app.core.config import settings
from app.models import (
    Business,
    Conversation,
    Lead,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    SmsDeliveryReceipt,
)
from app.services.owner_notifications import notify_owner, record_delivery_status
from app.services.sms import SmsResult


def _future_local_utc(local_hour: int, *, weekday: int, days_ahead: int = 7) -> datetime:
    """Mirrors test_booking_tools.py's helper of the same name."""
    import pytz

    local_tz = pytz.timezone("America/Los_Angeles")
    d = date.today() + timedelta(days=days_ahead)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return local_tz.localize(datetime.combine(d, time(local_hour, 0))).astimezone(UTC)


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("owner_phone_on_alert_list")]

# Alert templates must stay ASCII: one em dash flips the SMS to UCS-2 and
# roughly doubles its segment count (see app.services.owner_notifications).
_NON_GSM_MSG = "owner alert template contains a non-ASCII character"


def _business(**settings_overrides) -> Business:
    settings_json = {"notification_phone": "+12065551234", "booking_mode": "calendar"}
    settings_json.update(settings_overrides)
    return Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json=settings_json,
    )


def _stub_sms(monkeypatch, module_path: str) -> list[tuple[str, str]]:
    """Patch send_sms at `module_path` to record (to, body) calls instead of sending.

    Each call gets a distinct sid ("SM_test" on the first, "SM_test_2" etc.
    after) — like real Twilio sids, which are unique per message, and required
    now that SmsDeliveryReceipt.sid is a unique column.
    """
    calls: list[tuple[str, str]] = []

    async def _fake_send_sms(db, to: str, body: str, *, customer_of=None):
        calls.append((to, body))
        sid = "SM_test" if len(calls) == 1 else f"SM_test_{len(calls)}"
        return SmsResult(ok=True, status="sent", sid=sid)

    monkeypatch.setattr(module_path, _fake_send_sms)
    return calls


async def _ctx(db: AsyncSession, business_id, conversation_id=None):
    tokens = [db_session.set(db), current_business_id.set(str(business_id))]
    if conversation_id is not None:
        tokens.append(current_conversation_id.set(str(conversation_id)))
    return tokens


def _reset(tokens: list) -> None:
    for var, token in zip(
        [db_session, current_business_id, current_conversation_id], tokens, strict=False
    ):
        var.reset(token)


async def test_handoff_notifies_owner_when_phone_configured(db: AsyncSession, monkeypatch) -> None:
    calls = _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        await handoff_to_human.ainvoke(
            {
                "reason": "Wants to dispute last invoice.",
                "trigger": "customer_requested",
                "customer_name": "Jamie Rivera",
            }
        )
    finally:
        _reset(tokens)

    assert len(calls) == 1
    to, body = calls[0]
    assert to == "+12065551234"
    assert "Jamie Rivera" in body
    assert "dispute last invoice" in body
    assert body.isascii(), _NON_GSM_MSG


@pytest.mark.parametrize(
    "reason",
    [
        "Wants to reschedule a checkup",
        "Wants to reschedule a checkup.",
        "Wants to reschedule a checkup..",
        "  Wants to reschedule a checkup.  ",
    ],
)
async def test_handoff_notification_body_links_to_conversation(
    db: AsyncSession, monkeypatch, reason: str
) -> None:
    """Exact body: one period after the reason (regression for "checkup.. "),
    then a deep link to the conversation detail page."""
    calls = _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    # Trailing slash on purpose: the link must not come out as "//inbox".
    monkeypatch.setattr(settings, "frontend_base_url", "https://app.example.com/")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        await handoff_to_human.ainvoke(
            {"reason": reason, "trigger": "customer_requested", "customer_name": "Eric"}
        )
    finally:
        _reset(tokens)

    assert len(calls) == 1
    _, body = calls[0]
    # One period after the reason, then this person's own claim link on the
    # dashboard's domain (no doubled slash), with a long random token.
    prefix = "Test HVAC: Eric needs a callback - Wants to reschedule a checkup. Take it: "
    assert body.startswith(prefix)
    assert re.fullmatch(r"https://app\.example\.com/c/[A-Za-z0-9_-]{40,}", body[len(prefix) :])


async def test_handoff_skips_notification_without_owner_phone(
    db: AsyncSession, monkeypatch
) -> None:
    calls = _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business(notification_phone="")
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        await handoff_to_human.ainvoke({"reason": "Upset caller.", "trigger": "agent_judgment"})
    finally:
        _reset(tokens)

    assert calls == []


async def test_handoff_skips_notification_when_owner_opted_out_of_escalation_alerts(
    db: AsyncSession, monkeypatch
) -> None:
    calls = _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business(notify_on_escalation=False)
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        await handoff_to_human.ainvoke({"reason": "Upset caller.", "trigger": "agent_judgment"})
    finally:
        _reset(tokens)

    assert calls == []


async def test_create_lead_notifies_owner(db: AsyncSession, monkeypatch) -> None:
    calls = _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        await create_lead.ainvoke(
            {
                "customer_name": "Sam Lee",
                "customer_phone": "2065550100",
                "service_type": "AC Repair",
                "urgency": "emergency",
            }
        )
    finally:
        _reset(tokens)

    assert len(calls) == 1
    to, body = calls[0]
    assert to == "+12065551234"
    assert "Sam Lee" in body
    assert "AC Repair" in body
    assert "URGENT" in body
    assert body.isascii(), _NON_GSM_MSG


async def test_create_lead_reuse_path_does_not_double_notify(db: AsyncSession, monkeypatch) -> None:
    """Calling create_lead twice for the same conversation (the agent's
    documented retry behavior) must only alert the owner once — the second
    call takes the "reuse existing lead" branch, which returns before the
    notify_owner call this test's sibling exercises."""
    calls = _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        await create_lead.ainvoke(
            {
                "customer_name": "Sam Lee",
                "customer_phone": "2065550100",
                "service_type": "AC Repair",
            }
        )
        await create_lead.ainvoke(
            {
                "customer_name": "Sam Lee",
                "customer_phone": "2065550100",
                "service_type": "AC Repair",
                "preferred_time": "Tuesday afternoon",
            }
        )
    finally:
        _reset(tokens)

    assert len(calls) == 1


async def test_create_booking_notifies_owner(db: AsyncSession, monkeypatch) -> None:
    calls = _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    provider = Provider(business_id=biz.id, name="Alex Tech", skills_json=[])
    service = ServiceCatalogItem(business_id=biz.id, name="AC Repair", duration_min=60)
    db.add_all([biz, provider, service])
    await db.flush()
    db.add(
        ProviderAvailability(
            provider_id=provider.id, weekday=3, start_time=time(8, 0), end_time=time(17, 0)
        )
    )
    lead = Lead(business_id=biz.id, stage="new", service_id=service.id, source="chat")
    db.add(lead)
    await db.flush()

    tokens = await _ctx(db, biz.id)
    start = _future_local_utc(13, weekday=3)
    try:
        result = await create_booking.ainvoke(
            {
                "lead_id": str(lead.id),
                "provider_id": str(provider.id),
                "service_type": "AC Repair",
                "start_time": start.isoformat(),
            }
        )
    finally:
        _reset(tokens)

    assert "Booking confirmed" in result
    assert len(calls) == 1
    to, body = calls[0]
    assert to == "+12065551234"
    assert "AC Repair" in body
    assert body.isascii(), _NON_GSM_MSG


# ── Per-conversation trace of owner alerts ──────────────────────────


async def test_handoff_records_owner_alert_on_the_conversation(
    db: AsyncSession, monkeypatch
) -> None:
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        await handoff_to_human.ainvoke(
            {"reason": "Asked for a person.", "trigger": "customer_requested"}
        )
    finally:
        _reset(tokens)

    [record] = conv.owner_notifications
    assert record["event"] == "escalation"
    assert record["to"] == "+12065551234"
    assert record["status"] == "sent"
    assert record["sid"] == "SM_test"
    assert record["error"] is None
    assert datetime.fromisoformat(record["sent_at"]).tzinfo is not None


@pytest.mark.parametrize(
    ("event", "settings_overrides"),
    [
        ("lead", {"notification_phone": ""}),
        ("escalation", {"notify_on_escalation": False}),
    ],
    ids=["lead_with_no_owner_phone", "escalation_owner_opted_out_of_event"],
)
async def test_no_trace_when_no_alert_is_attempted(
    db: AsyncSession, monkeypatch, event: str, settings_overrides: dict
) -> None:
    """The trace records attempts only — a gated-off alert leaves no entry.

    A lead alert with no owner phone is skipped outright. An escalation with
    no phone is NOT skipped (it falls back to email; see
    test_email_fallback.py), but an owner who turned escalation alerts off
    gets nothing on any channel.
    """
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business(**settings_overrides)
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    await notify_owner(db, biz, event, "body", conversation_id=str(conv.id))

    assert conv.owner_notifications == []


async def test_send_exception_is_recorded_as_error(db: AsyncSession, monkeypatch) -> None:
    """send_sms blowing up must not raise out of notify_owner, and the trace
    should say so rather than silently omitting the attempt."""

    async def _boom(db, to: str, body: str, *, customer_of=None):
        raise RuntimeError("twilio down")

    monkeypatch.setattr("app.services.owner_notifications.send_sms", _boom)
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    await notify_owner(db, biz, "escalation", "body", conversation_id=str(conv.id))

    [record] = conv.owner_notifications
    assert record["status"] == "error"
    assert record["error"] == "twilio down"
    assert record["sid"] is None


@pytest.mark.parametrize(
    "conversation_id",
    [None, "", "call_not_a_uuid_abc123", str(uuid.uuid4())],
    ids=["none", "empty", "vapi_call_id", "unknown_uuid"],
)
async def test_unresolvable_conversation_still_sends_without_trace(
    db: AsyncSession, monkeypatch, conversation_id: str | None
) -> None:
    calls = _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    db.add(biz)
    await db.flush()

    await notify_owner(db, biz, "escalation", "body", conversation_id=conversation_id)

    assert len(calls) == 1


async def test_trace_never_lands_on_another_businesss_conversation(
    db: AsyncSession, monkeypatch
) -> None:
    """Tenant isolation: a conversation id from a different business is ignored."""
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    other_biz = _business()
    other_conv = Conversation(business_id=other_biz.id, channel="chat", status="open")
    db.add_all([biz, other_biz, other_conv])
    await db.flush()

    await notify_owner(db, biz, "escalation", "body", conversation_id=str(other_conv.id))

    assert other_conv.owner_notifications == []


async def test_multiple_alerts_append_in_order_and_keep_other_state(
    db: AsyncSession, monkeypatch
) -> None:
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(
        business_id=biz.id, channel="chat", status="open", state_json={"sentiment": {"score": 50}}
    )
    db.add_all([biz, conv])
    await db.flush()

    await notify_owner(db, biz, "lead", "first", conversation_id=str(conv.id))
    await notify_owner(db, biz, "escalation", "second", conversation_id=str(conv.id))
    await db.refresh(conv)  # proves the reassignment was persisted, not just in memory

    assert [r["event"] for r in conv.owner_notifications] == ["lead", "escalation"]
    assert conv.state_json["sentiment"] == {"score": 50}


async def test_create_lead_records_owner_alert(db: AsyncSession, monkeypatch) -> None:
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        await create_lead.ainvoke(
            {"customer_name": "Sam Lee", "customer_phone": "2065550100", "service_type": "AC"}
        )
    finally:
        _reset(tokens)

    assert [r["event"] for r in conv.owner_notifications] == ["lead"]


async def test_create_booking_records_owner_alert(db: AsyncSession, monkeypatch) -> None:
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    provider = Provider(business_id=biz.id, name="Alex Tech", skills_json=[])
    service = ServiceCatalogItem(business_id=biz.id, name="AC Repair", duration_min=60)
    db.add_all([biz, provider, service])
    await db.flush()
    db.add(
        ProviderAvailability(
            provider_id=provider.id, weekday=3, start_time=time(8, 0), end_time=time(17, 0)
        )
    )
    lead = Lead(business_id=biz.id, stage="new", service_id=service.id, source="chat")
    db.add(lead)
    await db.flush()
    conv = Conversation(business_id=biz.id, channel="chat", status="open", lead_id=lead.id)
    db.add(conv)
    await db.flush()

    tokens = await _ctx(db, biz.id, conv.id)
    try:
        result = await create_booking.ainvoke(
            {
                "lead_id": str(lead.id),
                "provider_id": str(provider.id),
                "service_type": "AC Repair",
                "start_time": _future_local_utc(13, weekday=3).isoformat(),
            }
        )
    finally:
        _reset(tokens)

    assert "Booking confirmed" in result
    assert [r["event"] for r in conv.owner_notifications] == ["booking"]


# ── Delivery-status receipts (backlog #32) ───────────────────────────────────


async def test_notify_owner_creates_delivery_receipt_when_sid_present(
    db: AsyncSession, monkeypatch
) -> None:
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    await notify_owner(db, biz, "escalation", "body", conversation_id=str(conv.id))

    receipt = (
        await db.execute(select(SmsDeliveryReceipt).where(SmsDeliveryReceipt.sid == "SM_test"))
    ).scalar_one()
    assert receipt.conversation_id == conv.id


async def test_no_delivery_receipt_when_send_has_no_sid(db: AsyncSession, monkeypatch) -> None:
    async def _fake_send_sms(db, to: str, body: str, *, customer_of=None):
        return SmsResult(ok=False, status="opted_out", sid=None)

    monkeypatch.setattr("app.services.owner_notifications.send_sms", _fake_send_sms)
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()

    await notify_owner(db, biz, "escalation", "body", conversation_id=str(conv.id))

    receipts = (await db.execute(select(SmsDeliveryReceipt))).scalars().all()
    assert receipts == []


@pytest.mark.parametrize(
    "delivery_status,error_code",
    [
        ("delivered", None),
        ("undelivered", "30044"),
        ("failed", "30003"),
        ("sent", None),
    ],
)
async def test_record_delivery_status_updates_matching_alert(
    db: AsyncSession, monkeypatch, delivery_status: str, error_code: str | None
) -> None:
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()
    await notify_owner(db, biz, "escalation", "body", conversation_id=str(conv.id))

    matched = await record_delivery_status(db, "SM_test", delivery_status, error_code)

    assert matched is True
    [record] = conv.owner_notifications
    assert record["delivery_status"] == delivery_status
    assert record["delivery_error_code"] == error_code
    assert datetime.fromisoformat(record["delivery_status_at"]).tzinfo is not None


async def test_record_delivery_status_unknown_sid_is_a_noop(db: AsyncSession) -> None:
    assert await record_delivery_status(db, "SM_nonexistent", "delivered", None) is False


async def test_record_delivery_status_terminal_state_is_not_overwritten(
    db: AsyncSession, monkeypatch
) -> None:
    """A late 'sent' callback arriving after 'delivered' must not regress it —
    Twilio callbacks aren't guaranteed to arrive in order."""
    _stub_sms(monkeypatch, "app.services.owner_notifications.send_sms")
    biz = _business()
    conv = Conversation(business_id=biz.id, channel="chat", status="open")
    db.add_all([biz, conv])
    await db.flush()
    await notify_owner(db, biz, "escalation", "body", conversation_id=str(conv.id))

    assert await record_delivery_status(db, "SM_test", "delivered", None) is True
    assert await record_delivery_status(db, "SM_test", "sent", None) is True

    [record] = conv.owner_notifications
    assert record["delivery_status"] == "delivered"
