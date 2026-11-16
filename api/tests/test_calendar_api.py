"""GET /api/v1/calendar: bookings plus read-only Google Calendar events for the dashboard view.

Uses the in-memory SQLite DB with get_db/get_current_user overridden, like
test_bookings_api. Google is stubbed by replacing `_list_calendar_events`
with fixed events in Google's own format (or a function that raises).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
import pytz
from google.auth.exceptions import RefreshError
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.adapters.booking import google_calendar
from app.api.v1.calendar import RECONNECT_MESSAGE, RETRY_MESSAGE
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import Booking, Business, Customer, Integration

pytestmark = pytest.mark.asyncio

PACIFIC = pytz.timezone("America/Los_Angeles")
BIZ_ID = uuid.UUID("c0ca0001-1111-4111-8111-111111111111")
OTHER_BIZ_ID = uuid.UUID("c0ca0002-2222-4222-8222-222222222222")
# A fixed week (Mon 2026-11-16 .. Sun 2026-11-22) well clear of DST changes.
WEEK_START = date(2026, 11, 16)
WEEK_END = date(2026, 11, 22)
OUR_EVENT_ID = "avansa-own-event"


def _pacific(day: date, hour: int, minute: int = 0) -> datetime:
    """A wall-clock time in Pacific on `day`, as aware UTC."""
    return PACIFIC.localize(datetime(day.year, day.month, day.day, hour, minute)).astimezone(UTC)


def _booking(business_id: uuid.UUID, start: datetime, hours: float = 1, **extra: Any) -> Booking:
    """A booking row starting at `start`, lasting `hours`."""
    return Booking(
        id=uuid.uuid4(),
        business_id=business_id,
        start_time=start,
        end_time=start + timedelta(hours=hours),
        status=extra.pop("status", "scheduled"),
        sync_status="synced",
        **extra,
    )


def _google_event(event_id: str, start: datetime, end: datetime, **extra: Any) -> dict[str, Any]:
    """A timed Google event in Google's API format."""
    return {
        "id": event_id,
        "summary": f"Event {event_id}",
        "htmlLink": f"https://calendar.google.com/event?eid={event_id}",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
        **extra,
    }


@pytest_asyncio.fixture
async def client(db):
    """An API client logged in as the owner of BIZ_ID (Pacific time), plus the session."""
    db.add_all(
        [
            Business(
                id=BIZ_ID,
                name="Test HVAC",
                timezone="America/Los_Angeles",
                vertical="hvac",
                plan="pilot",
            ),
            Business(
                id=OTHER_BIZ_ID,
                name="Other",
                timezone="America/New_York",
                vertical="hvac",
                plan="pilot",
            ),
        ]
    )
    await db.flush()

    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: AuthUser(
        id=uuid.uuid4(), email="owner@test.com", business_id=BIZ_ID, role="owner"
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
            yield c, db
    finally:
        app.dependency_overrides.clear()


async def _get_week(c: AsyncClient) -> dict[str, Any]:
    """GET the calendar for the fixed test week and return the JSON body."""
    resp = await c.get(
        "/api/v1/calendar",
        params={"start_date": WEEK_START.isoformat(), "end_date": WEEK_END.isoformat()},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _connect_google(db, events_or_error: list[dict[str, Any]] | Exception, monkeypatch) -> None:
    """Connect Google for BIZ_ID; its calendar returns the events, or raises the error."""
    db.add(Integration(business_id=BIZ_ID, provider="google_calendar", access_token="token"))

    def fake_list(integration, start_utc, end_utc):
        if isinstance(events_or_error, Exception):
            raise events_or_error
        return events_or_error

    monkeypatch.setattr(google_calendar, "_list_calendar_events", fake_list)


async def test_bookings_in_range_without_google(client):
    """No Google connection: the week's non-cancelled bookings come back (with the
    customer's name and the business timezone), Google says not_connected, and
    bookings outside the range, cancelled ones, and another business's are left out."""
    c, db = client
    customer = Customer(id=uuid.uuid4(), business_id=BIZ_ID, name="Dana", phone="+12065550100")
    db.add(customer)
    inside = _booking(BIZ_ID, _pacific(WEEK_START, 10), customer_id=customer.id)
    # Starts Sunday 11pm before the week, ends Monday 1am: overlaps, so it shows.
    straddles_start = _booking(BIZ_ID, _pacific(WEEK_START - timedelta(days=1), 23), hours=2)
    ends_before = _booking(BIZ_ID, _pacific(WEEK_START - timedelta(days=1), 9))
    day_after_end = _booking(BIZ_ID, _pacific(WEEK_END + timedelta(days=1), 0))
    cancelled = _booking(BIZ_ID, _pacific(WEEK_START, 14), status="cancelled")
    other_tenant = _booking(OTHER_BIZ_ID, _pacific(WEEK_START, 10))
    db.add_all([inside, straddles_start, ends_before, day_after_end, cancelled, other_tenant])
    await db.flush()

    body = await _get_week(c)

    assert [b["id"] for b in body["bookings"]] == [str(straddles_start.id), str(inside.id)]
    assert body["bookings"][1]["customer_name"] == "Dana"
    assert body["bookings"][1]["business_timezone"] == "America/Los_Angeles"
    assert body["timezone"] == "America/Los_Angeles"
    assert body["google"] == {"status": "not_connected", "events": [], "error": None}


async def test_range_is_midnight_to_midnight_in_business_timezone(client):
    """The range runs from local midnight of start_date to local midnight after
    end_date. Over the 2026-11-01 fall-back day the single day is 25 hours long."""
    c, _ = client
    resp = await c.get(
        "/api/v1/calendar", params={"start_date": "2026-11-01", "end_date": "2026-11-01"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    start = datetime.fromisoformat(body["start"])
    end = datetime.fromisoformat(body["end"])
    assert start == datetime(2026, 11, 1, 7, 0, tzinfo=UTC)  # midnight PDT
    assert end == datetime(2026, 11, 2, 8, 0, tzinfo=UTC)  # midnight PST
    assert end - start == timedelta(hours=25)


async def test_google_events_are_filtered_and_shaped(client, monkeypatch):
    """Google connected: Avansa's own booking event and cancelled events are dropped;
    the rest come back sorted by start. An untitled event reads "Busy", an all-day
    event is flagged all_day and not busy (Google defaults those to free), a
    "free" event and a declined invite are not busy, a plain event is busy."""
    c, db = client
    db.add(
        _booking(
            BIZ_ID,
            _pacific(WEEK_START, 9),
            external_system="google_calendar",
            external_booking_id=OUR_EVENT_ID,
        )
    )
    day = WEEK_START + timedelta(days=1)
    events = [
        _google_event("dentist", _pacific(day, 15), _pacific(day, 16)),
        _google_event(OUR_EVENT_ID, _pacific(WEEK_START, 9), _pacific(WEEK_START, 10)),
        _google_event("called-off", _pacific(day, 8), _pacific(day, 9), status="cancelled"),
        {
            "id": "untitled",
            "start": {"dateTime": _pacific(day, 11).isoformat()},
            "end": {"dateTime": _pacific(day, 12).isoformat()},
        },
        {
            "id": "vacation",
            "summary": "Vacation",
            "start": {"date": "2026-11-20"},
            "end": {"date": "2026-11-21"},
            "transparency": "transparent",
        },
        _google_event("lunch", _pacific(day, 12), _pacific(day, 13), transparency="transparent"),
        _google_event(
            "declined",
            _pacific(day, 13),
            _pacific(day, 14),
            attendees=[{"self": True, "responseStatus": "declined"}],
        ),
    ]
    _connect_google(db, events, monkeypatch)
    await db.flush()

    google = (await _get_week(c))["google"]

    assert google["status"] == "ok"
    by_id = {event["id"]: event for event in google["events"]}
    assert [event["id"] for event in google["events"]] == [
        "untitled",
        "lunch",
        "declined",
        "dentist",
        "vacation",
    ]
    assert by_id["untitled"]["title"] == "Busy"
    assert by_id["dentist"] == {
        "id": "dentist",
        "title": "Event dentist",
        "start": _pacific(day, 15).isoformat().replace("+00:00", "Z"),
        "end": _pacific(day, 16).isoformat().replace("+00:00", "Z"),
        "all_day": False,
        "busy": True,
        "html_link": "https://calendar.google.com/event?eid=dentist",
    }
    assert by_id["vacation"]["all_day"] is True
    assert datetime.fromisoformat(by_id["vacation"]["start"]) == _pacific(date(2026, 11, 20), 0)
    assert {
        event_id: by_id[event_id]["busy"] for event_id in ("vacation", "lunch", "declined")
    } == {
        "vacation": False,
        "lunch": False,
        "declined": False,
    }


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            RefreshError("invalid_grant"), RECONNECT_MESSAGE, id="revoked-access-asks-to-reconnect"
        ),
        pytest.param(RuntimeError("503 backend error"), RETRY_MESSAGE, id="outage-asks-to-retry"),
    ],
)
async def test_google_failure_keeps_bookings_and_explains(client, monkeypatch, error, message):
    """Google can't be read: the response is still 200 with the week's bookings,
    Google's status is "error" with the matching owner-facing message and no
    events, and the integration row is left in place (a GET never disconnects)."""
    c, db = client
    booking = _booking(BIZ_ID, _pacific(WEEK_START, 10))
    db.add(booking)
    _connect_google(db, error, monkeypatch)
    await db.flush()

    body = await _get_week(c)

    assert [b["id"] for b in body["bookings"]] == [str(booking.id)]
    assert body["google"] == {"status": "error", "events": [], "error": message}
    assert await db.scalar(select(Integration).where(Integration.business_id == BIZ_ID)) is not None


@pytest.mark.parametrize(
    ("start_date", "end_date", "expected_status"),
    [
        pytest.param("2026-11-16", "2026-11-16", 200, id="single-day-ok"),
        pytest.param("2026-11-01", "2026-12-12", 200, id="42-days-is-the-max"),
        pytest.param("2026-11-01", "2026-12-13", 400, id="43-days-rejected"),
        pytest.param("2026-11-16", "2026-11-15", 400, id="end-before-start-rejected"),
        pytest.param("not-a-date", "2026-11-15", 422, id="malformed-date-rejected"),
    ],
)
async def test_range_validation(client, start_date, end_date, expected_status):
    """Range rules: 1 to 42 days inclusive are accepted; wider or backwards
    ranges get 400; a malformed date gets FastAPI's 422."""
    c, _ = client
    resp = await c.get("/api/v1/calendar", params={"start_date": start_date, "end_date": end_date})
    assert resp.status_code == expected_status, resp.text
