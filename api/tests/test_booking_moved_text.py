"""Tests for texting the customer when the business moves or cancels their booking.

Covers the message wording (app.services.booking_notifications) and both move
endpoints: PATCH /bookings/{id} with new times (Calendar drag, booking page)
and POST /bookings/{id}/reschedule, plus both cancel endpoints (PATCH
status=cancelled, POST /bookings/{id}/cancel). Endpoint tests stub send_sms to record
what would have been sent.
"""

from __future__ import annotations

import uuid
import zoneinfo
from datetime import UTC, datetime, time, timedelta
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import (
    Booking,
    Business,
    Customer,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    ToolLog,
)
from app.services import booking_notifications
from app.services.booking_notifications import (
    CANCELLED_TEXT_LOG_NAME,
    MOVED_TEXT_LOG_NAME,
    cancelled_text_body,
    display_phone,
    moved_text_body,
)
from app.services.sms import SmsResult

PT = zoneinfo.ZoneInfo("America/Los_Angeles")
BIZ_ID = uuid.UUID("b00b0012-2222-4222-8222-222222222222")
USER_ID = uuid.UUID("b00b0013-3333-4333-8333-333333333333")
CUSTOMER_PHONE = "+14255550123"


def _next_monday_at(hour: int) -> datetime:
    """Next Monday at `hour`:00 Pacific, as UTC — always in the future and inside provider hours."""
    today = datetime.now(tz=PT).date()
    days = (0 - today.weekday()) % 7 or 7
    monday = today + timedelta(days=days)
    return datetime.combine(monday, time(hour, 0), tzinfo=PT).astimezone(UTC)


# ── Message wording ──────────────────────────────────────────────────────────


def _business(phone: str | None) -> Business:
    return Business(
        name="Mike's HVAC",
        vertical="hvac",
        plan="pilot",
        timezone="America/Los_Angeles",
        business_phone=phone,
    )


def test_body_same_day_move_names_the_day_once() -> None:
    """9 AM to 11 AM on the same Tuesday, business has a phone: one day, both times, a call line."""
    old = datetime(2026, 11, 17, 9, 0, tzinfo=PT)
    new = datetime(2026, 11, 17, 11, 0, tzinfo=PT)
    body = moved_text_body(_business("(425) 555-0100"), "Sam", old, new)
    assert body == (
        "Hi Sam, Mike's HVAC moved your appointment on Tue Nov 17 from 9:00 AM to 11:00 AM. "
        "Questions? Call (425) 555-0100. Reply STOP to opt out."
    )


def test_body_different_day_no_phone_placeholder_name() -> None:
    """Moved to the next day, no business phone, saved name "unknown": both days, no call line, no name."""
    old = datetime(2026, 11, 17, 9, 0, tzinfo=PT)
    new = datetime(2026, 11, 18, 14, 30, tzinfo=PT)
    body = moved_text_body(_business(None), "unknown", old, new)
    assert body == (
        "Hi, Mike's HVAC moved your appointment from Tue Nov 17 at 9:00 AM to "
        "Wed Nov 18 at 2:30 PM. Reply STOP to opt out."
    )


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        pytest.param("+14258328394", "(425) 832-8394", id="us-e164"),
        pytest.param("425-832-8394", "(425) 832-8394", id="us-dashed"),
        pytest.param("+442071838750", "+442071838750", id="international-as-stored"),
        pytest.param(" ext. 12 ", "ext. 12", id="not-a-number-trimmed"),
    ],
)
def test_display_phone(stored: str, shown: str) -> None:
    """Business phones read naturally in the text: US numbers formatted, others left as stored."""
    assert display_phone(stored) == shown


def test_body_uses_business_timezone() -> None:
    """Times given in UTC are shown in the business's local time (17:00 UTC is 9:00 AM Pacific in November)."""
    old = datetime(2026, 11, 17, 17, 0, tzinfo=UTC)
    new = datetime(2026, 11, 17, 19, 0, tzinfo=UTC)
    body = moved_text_body(_business(None), "Sam", old, new)
    assert "from 9:00 AM to 11:00 AM" in body


# ── Endpoints ────────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def setup(db: AsyncSession) -> Any:
    """A business, one customer with a phone, a booking next Monday 9-10 AM, and a client."""
    db.add(
        Business(
            id=BIZ_ID,
            name="Mike's HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="pilot",
            settings_json={},
        )
    )
    service = ServiceCatalogItem(id=uuid.uuid4(), business_id=BIZ_ID, name="AC Repair", duration_min=60)
    provider = Provider(id=uuid.uuid4(), business_id=BIZ_ID, name="Mike", skills_json=["ac"])
    customer = Customer(id=uuid.uuid4(), business_id=BIZ_ID, name="Sam", phone=CUSTOMER_PHONE)
    db.add_all([service, provider, customer])
    await db.flush()
    for weekday in range(0, 5):
        db.add(
            ProviderAvailability(
                id=uuid.uuid4(),
                provider_id=provider.id,
                weekday=weekday,
                start_time=time(8, 0),
                end_time=time(18, 0),
            )
        )
    start = _next_monday_at(9)
    booking = Booking(
        id=uuid.uuid4(),
        business_id=BIZ_ID,
        service_id=service.id,
        provider_id=provider.id,
        customer_id=customer.id,
        start_time=start,
        end_time=start + timedelta(hours=1),
        status="scheduled",
        external_system="native",
    )
    db.add(booking)
    await db.flush()

    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: AuthUser(
        id=USER_ID, email="t@e.com", business_id=BIZ_ID, role="owner"
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            yield client, booking, customer, provider, service
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace send_sms in the notifier with a recorder that reports every text as sent."""
    calls: list[dict[str, Any]] = []

    async def _fake_send_sms(db, to: str, body: str, media_url=None):  # noqa: ANN001
        calls.append({"to": to, "body": body})
        return SmsResult(ok=True, sid="SM123", status="sent")

    monkeypatch.setattr(booking_notifications, "send_sms", _fake_send_sms)
    return calls


def _times(hour: int) -> dict[str, str]:
    start = _next_monday_at(hour)
    return {"start_time": start.isoformat(), "end_time": (start + timedelta(hours=1)).isoformat()}


async def test_patch_move_texts_customer_the_new_time(setup, sent, db: AsyncSession) -> None:
    """Owner drags 9-10 AM to 11 AM-noon: one text to the customer's number, as a customer text,
    naming both times; the response says "sent" and an audit row is written."""
    client, booking, *_ = setup
    resp = await client.patch(f"/api/v1/bookings/{booking.id}", json=_times(11))
    assert resp.status_code == 200, resp.text
    assert resp.json()["customer_text_status"] == "sent"

    assert len(sent) == 1
    assert sent[0]["to"] == CUSTOMER_PHONE
    assert "from 9:00 AM to 11:00 AM" in sent[0]["body"]

    logs = (await db.execute(select(ToolLog).where(ToolLog.tool_name == MOVED_TEXT_LOG_NAME))).scalars().all()
    assert len(logs) == 1
    assert logs[0].output_json["status"] == "sent"


async def test_reschedule_endpoint_texts_customer(setup, sent) -> None:
    """POST /reschedule (the API path) texts the customer the same way."""
    client, booking, *_ = setup
    resp = await client.post(f"/api/v1/bookings/{booking.id}/reschedule", json=_times(14))
    assert resp.status_code == 200, resp.text
    assert resp.json()["customer_text_status"] == "sent"
    assert len(sent) == 1
    assert "to 2:00 PM" in sent[0]["body"]


async def test_no_phone_on_file_sends_nothing(setup, sent, db: AsyncSession) -> None:
    """Customer has no phone: the move saves, no text, status "no_phone"."""
    client, booking, customer, *_ = setup
    customer.phone = None
    await db.flush()
    resp = await client.patch(f"/api/v1/bookings/{booking.id}", json=_times(11))
    assert resp.json()["customer_text_status"] == "no_phone"
    assert sent == []


async def test_move_into_the_past_sends_nothing(setup, sent) -> None:
    """Moving a booking to a time that already passed is a record fix: no text, status "in_past"."""
    client, booking, *_ = setup
    past = datetime.now(UTC) - timedelta(days=2)
    resp = await client.patch(
        f"/api/v1/bookings/{booking.id}",
        json={"start_time": past.isoformat(), "end_time": (past + timedelta(hours=1)).isoformat()},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["customer_text_status"] == "in_past"
    assert sent == []


async def test_status_only_edit_sends_nothing(setup, sent) -> None:
    """Marking a booking completed doesn't move it: no text, no status field."""
    client, booking, *_ = setup
    resp = await client.patch(f"/api/v1/bookings/{booking.id}", json={"status": "completed"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["customer_text_status"] is None
    assert sent == []


async def test_overlap_rejection_sends_nothing(setup, sent, db: AsyncSession) -> None:
    """A move onto another booking for the same provider is a 409, and the customer isn't texted."""
    client, booking, customer, provider, service = setup
    other_start = _next_monday_at(11)
    db.add(
        Booking(
            id=uuid.uuid4(),
            business_id=BIZ_ID,
            service_id=service.id,
            provider_id=provider.id,
            customer_id=customer.id,
            start_time=other_start,
            end_time=other_start + timedelta(hours=1),
            status="scheduled",
            external_system="native",
        )
    )
    await db.flush()
    resp = await client.patch(f"/api/v1/bookings/{booking.id}", json=_times(11))
    assert resp.status_code == 409
    assert sent == []


# ── Cancellations ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("phone", "name", "expected"),
    [
        pytest.param(
            "(425) 555-0100",
            "Sam",
            "Hi Sam, Mike's HVAC cancelled your appointment on Tue Nov 17 at 9:00 AM. "
            "Questions or want to rebook? Call (425) 555-0100. Reply STOP to opt out.",
            id="with-business-phone",
        ),
        pytest.param(
            None,
            "unknown",
            "Hi, Mike's HVAC cancelled your appointment on Tue Nov 17 at 9:00 AM. "
            "Reply STOP to opt out.",
            id="no-phone-placeholder-name",
        ),
    ],
)
def test_cancelled_body(phone: str | None, name: str, expected: str) -> None:
    """The cancellation text names the day and time; the rebook line appears only when
    the business has a phone; a placeholder name gives a bare "Hi,"."""
    start = datetime(2026, 11, 17, 9, 0, tzinfo=PT)
    assert cancelled_text_body(_business(phone), name, start) == expected


@pytest.mark.parametrize(
    ("method", "path_suffix", "body"),
    [
        pytest.param("patch", "", {"status": "cancelled"}, id="patch-status-cancelled"),
        pytest.param("post", "/cancel", None, id="post-cancel"),
    ],
)
async def test_cancel_texts_customer(setup, sent, db: AsyncSession, method, path_suffix, body) -> None:
    """Owner cancels next Monday's 9 AM booking (either endpoint): one text to the customer
    naming the time, status "sent", the booking is cancelled, and an audit row is written."""
    client, booking, *_ = setup
    url = f"/api/v1/bookings/{booking.id}{path_suffix}"
    resp = await (client.patch(url, json=body) if method == "patch" else client.post(url))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "cancelled"
    assert resp.json()["customer_text_status"] == "sent"

    assert len(sent) == 1
    assert sent[0]["to"] == CUSTOMER_PHONE
    assert "cancelled your appointment" in sent[0]["body"]
    assert "at 9:00 AM" in sent[0]["body"]

    logs = (
        await db.execute(select(ToolLog).where(ToolLog.tool_name == CANCELLED_TEXT_LOG_NAME))
    ).scalars().all()
    assert len(logs) == 1
    assert logs[0].output_json["status"] == "sent"


async def test_cancelling_twice_texts_once(setup, sent) -> None:
    """A repeated cancel (double click, retry) doesn't text again: the second says "unchanged"."""
    client, booking, *_ = setup
    first = await client.post(f"/api/v1/bookings/{booking.id}/cancel")
    second = await client.post(f"/api/v1/bookings/{booking.id}/cancel")
    assert first.json()["customer_text_status"] == "sent"
    assert second.json()["customer_text_status"] == "unchanged"
    assert len(sent) == 1


async def test_cancel_past_booking_sends_nothing(setup, sent, db: AsyncSession) -> None:
    """Cancelling a booking whose time already passed is a record fix: no text, status "in_past"."""
    client, booking, *_ = setup
    booking.start_time = datetime.now(UTC) - timedelta(days=2)
    booking.end_time = booking.start_time + timedelta(hours=1)
    await db.flush()
    resp = await client.post(f"/api/v1/bookings/{booking.id}/cancel")
    assert resp.status_code == 200, resp.text
    assert resp.json()["customer_text_status"] == "in_past"
    assert sent == []


async def test_cancel_no_phone_sends_nothing(setup, sent, db: AsyncSession) -> None:
    """Customer has no phone: the booking is still cancelled, no text, status "no_phone"."""
    client, booking, customer, *_ = setup
    customer.phone = None
    await db.flush()
    resp = await client.patch(f"/api/v1/bookings/{booking.id}", json={"status": "cancelled"})
    assert resp.json()["status"] == "cancelled"
    assert resp.json()["customer_text_status"] == "no_phone"
    assert sent == []


async def test_cancel_opted_out_customer_is_not_texted(setup, db: AsyncSession, monkeypatch) -> None:
    """Customer texted STOP: the real send_sms refuses (Twilio blanked), status "opted_out"."""
    from app.core.config import settings
    from app.services.sms import record_opt_out

    monkeypatch.setattr(settings, "twilio_account_sid", "")
    client, booking, *_ = setup
    await record_opt_out(db, CUSTOMER_PHONE, None)
    resp = await client.post(f"/api/v1/bookings/{booking.id}/cancel")
    assert resp.json()["customer_text_status"] == "opted_out"
