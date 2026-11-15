"""Availability skips time blocked on the business's Google Calendar (BACKLOG #12).

Owners block time straight on their connected Google Calendar (a day off, a
supplier visit). Availability used to read only Avansa's own bookings, so the
AI could book over that block. Google is stubbed: `_list_calendar_events` is
replaced with a fixed list of events, in Google's own event format.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import pytest
import pytz
from sqlalchemy import select

from app.adapters.booking import google_calendar
from app.adapters.booking.google_calendar import (
    _blocks_time,
    _event_window,
    google_busy_windows,
)
from app.agents.adapters.base import AvailabilityRequest
from app.agents.adapters.native import NativeCalendarAdapter
from app.models import (
    Booking,
    Business,
    Integration,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
)

PACIFIC = pytz.timezone("America/Los_Angeles")
# A Monday far enough ahead that no slot is "in the past".
DAY = date.today() + timedelta(days=(7 - date.today().weekday()) % 7 + 7)
OUR_EVENT_ID = "avansa-booking-event"


def _pacific(hour: int, minute: int = 0) -> datetime:
    """A time on DAY in the business's timezone."""
    return PACIFIC.localize(datetime.combine(DAY, time(hour, minute)))


def _timed_event(start_hour: int, end_hour: int, **extra: Any) -> dict[str, Any]:
    """A Google event from start_hour to end_hour Pacific on DAY."""
    return {
        "id": extra.pop("id", f"event-{start_hour}"),
        "start": {"dateTime": _pacific(start_hour).isoformat()},
        "end": {"dateTime": _pacific(end_hour).isoformat()},
        **extra,
    }


async def _business_with_two_techs(
    db, *, google_connected: bool
) -> tuple[Business, ServiceCatalogItem]:
    """A business open 8am-6pm Monday with two technicians and a 1-hour service."""
    business = Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={},
    )
    service = ServiceCatalogItem(business_id=business.id, name="AC Repair", duration_min=60)
    techs = [Provider(business_id=business.id, name=name) for name in ("Mike", "Carlos")]
    db.add_all([business, service, *techs])
    await db.flush()
    db.add_all(
        ProviderAvailability(
            provider_id=tech.id, weekday=0, start_time=time(8, 0), end_time=time(18, 0)
        )
        for tech in techs
    )
    if google_connected:
        db.add(
            Integration(business_id=business.id, provider="google_calendar", access_token="token")
        )
    await db.flush()
    return business, service


def _calendar_has(monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any]]) -> None:
    """Make the connected Google Calendar return `events`."""
    monkeypatch.setattr(
        google_calendar, "_list_calendar_events", lambda integration, start, end: events
    )


async def _open_starts(db, business: Business, service: ServiceCatalogItem) -> dict[str, set[int]]:
    """Each technician's open start hours on DAY, e.g. {"Mike": {8, 9, ...}}."""
    slots = await NativeCalendarAdapter(db).get_availability(
        AvailabilityRequest(
            business_id=str(business.id),
            service_id=str(service.id),
            date_range_start=DAY,
            date_range_end=DAY,
        )
    )
    starts: dict[str, set[int]] = {}
    for slot in slots:
        local = slot.start.astimezone(PACIFIC)
        if local.minute == 0:
            starts.setdefault(slot.provider_name, set()).add(local.hour)
    return starts


@pytest.mark.parametrize(
    ("event", "blocks"),
    [
        pytest.param(_timed_event(10, 11), True, id="plain-event"),
        pytest.param(_timed_event(10, 11, id=OUR_EVENT_ID), False, id="avansas-own-booking"),
        pytest.param(_timed_event(10, 11, status="cancelled"), False, id="cancelled"),
        pytest.param(_timed_event(10, 11, transparency="transparent"), False, id="marked-free"),
        pytest.param(
            _timed_event(10, 11, attendees=[{"self": True, "responseStatus": "declined"}]),
            False,
            id="declined-invite",
        ),
        pytest.param(
            _timed_event(10, 11, attendees=[{"self": True, "responseStatus": "accepted"}]),
            True,
            id="accepted-invite",
        ),
    ],
)
def test_which_calendar_events_block_time(event: dict[str, Any], blocks: bool) -> None:
    """Events block time unless they're Avansa's own booking, cancelled,
    marked free, or an invitation the owner declined."""
    assert _blocks_time(event, {OUR_EVENT_ID}) is blocks


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        pytest.param(
            _timed_event(10, 11),
            (_pacific(10).astimezone(timezone.utc), _pacific(11).astimezone(timezone.utc)),
            id="timed",
        ),
        pytest.param(
            {
                "start": {"date": DAY.isoformat()},
                "end": {"date": (DAY + timedelta(days=1)).isoformat()},
            },
            (
                _pacific(0).astimezone(timezone.utc),
                (_pacific(0) + timedelta(days=1)).astimezone(timezone.utc),
            ),
            id="all-day-in-business-timezone",
        ),
        pytest.param({"start": {}, "end": {}}, None, id="no-times"),
    ],
)
def test_event_window(event: dict[str, Any], expected: tuple[datetime, datetime] | None) -> None:
    """Timed events keep their times; an all-day event covers the whole day
    in the business's timezone; an event with no times is ignored."""
    assert _event_window(event, PACIFIC) == expected


async def test_a_google_block_removes_that_time_for_every_technician(db, monkeypatch) -> None:
    """Owner blocked 10-11am on Google: neither technician is offered 10am
    (a 1-hour job would overlap) or any start inside the block; 9am and 11am
    stay open."""
    business, service = await _business_with_two_techs(db, google_connected=True)
    _calendar_has(monkeypatch, [_timed_event(10, 11)])

    starts = await _open_starts(db, business, service)

    for tech in ("Mike", "Carlos"):
        assert 10 not in starts[tech]
        assert {9, 11} <= starts[tech]


async def test_avansas_own_booking_event_does_not_block_the_other_technician(
    db, monkeypatch
) -> None:
    """Mike's 2pm booking is synced to Google. Its event must not block
    Carlos: only Mike loses 2pm (through the booking itself)."""
    business, service = await _business_with_two_techs(db, google_connected=True)
    mike = next(
        p for p in (await db.run_sync(lambda s: s.query(Provider).all())) if p.name == "Mike"
    )
    db.add(
        Booking(
            business_id=business.id,
            service_id=service.id,
            provider_id=mike.id,
            start_time=_pacific(14).astimezone(timezone.utc),
            end_time=_pacific(15).astimezone(timezone.utc),
            status="scheduled",
            external_system="google_calendar",
            external_booking_id=OUR_EVENT_ID,
        )
    )
    await db.flush()
    _calendar_has(monkeypatch, [_timed_event(14, 15, id=OUR_EVENT_ID)])

    starts = await _open_starts(db, business, service)

    assert 14 not in starts["Mike"]
    assert 14 in starts["Carlos"]


async def test_without_google_connected_the_calendar_is_never_read(db, monkeypatch) -> None:
    """A business without Google Calendar: no Google call, and 10am is open."""
    business, service = await _business_with_two_techs(db, google_connected=False)

    def _must_not_be_called(*_args: Any) -> list[dict[str, Any]]:
        raise AssertionError("read Google for a business that never connected it")

    monkeypatch.setattr(google_calendar, "_list_calendar_events", _must_not_be_called)

    starts = await _open_starts(db, business, service)

    assert 10 in starts["Mike"]


async def test_when_google_cannot_be_read_availability_falls_back_and_logs(
    db, monkeypatch, caplog
) -> None:
    """Google errors (revoked access, outage): the lookup logs an error and
    availability falls back to Avansa's own bookings instead of offering
    nothing."""
    business, service = await _business_with_two_techs(db, google_connected=True)

    def _google_down(*_args: Any) -> list[dict[str, Any]]:
        raise RuntimeError("Google unavailable")

    monkeypatch.setattr(google_calendar, "_list_calendar_events", _google_down)

    with caplog.at_level(logging.ERROR, logger=google_calendar.__name__):
        windows = await google_busy_windows(db, business.id, _pacific(0), _pacific(23), PACIFIC)
        starts = await _open_starts(db, business, service)

    assert windows == []
    assert 10 in starts["Mike"]
    assert "Google busy lookup failed" in caplog.text


async def test_dashboard_availability_also_skips_google_blocks(db, monkeypatch) -> None:
    """The dashboard's availability (GoogleCalendarAdapter, used by GET
    /availability) leaves out the 10-11am Google block too, for both
    technicians, and keeps 9am and 11am."""
    from app.adapters.booking import AvailabilityRequest as DashboardRequest
    from app.adapters.booking.google_calendar import GoogleCalendarAdapter

    business, service = await _business_with_two_techs(db, google_connected=True)
    _calendar_has(monkeypatch, [_timed_event(10, 11)])
    integration = await db.scalar(select(Integration).where(Integration.business_id == business.id))

    slots = await GoogleCalendarAdapter(db, business.id, integration).get_availability(
        DashboardRequest(
            business_id=business.id,
            service_id=service.id,
            date_from=_pacific(0),
            date_to=_pacific(23),
        )
    )

    start_hours = {
        s.start_time.astimezone(PACIFIC).hour
        for s in slots
        if s.start_time.astimezone(PACIFIC).minute == 0
    }
    assert 10 not in start_hours
    assert {9, 11} <= start_hours
