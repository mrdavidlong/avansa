"""Tests for GoogleCalendarAdapter — focused on the video-meeting (Google Meet)
behavior layered on top of the native scheduler.

The real Google API is never called: ``_build_service`` is monkeypatched to
return a fake that records the insert kwargs/body and returns a canned event.
"""

from __future__ import annotations

import uuid
import zoneinfo
from datetime import datetime, time, timedelta, timezone

import pytest

from app.adapters.booking.base import BookingPayload
from app.adapters.booking.google_calendar import GoogleCalendarAdapter, _extract_meeting_url
from app.models import (
    Booking,
    Business,
    Integration,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    business_video_meeting_enabled,
)

# asyncio_mode = "auto" (pyproject) auto-marks async tests, so no module-level
# pytest.mark.asyncio — that would wrongly mark the sync tests below too.

PT = zoneinfo.ZoneInfo("America/Los_Angeles")
# Avoid all-numeric UUIDs in SQLite tests (aiosqlite parses them as floats).
BIZ_ID = uuid.UUID("c0c0c001-1111-4111-8111-111111111111")

MEET_LINK = "https://meet.google.com/abc-defg-hij"


class _FakeEvents:
    """Records insert calls and returns a canned created event."""

    def __init__(self, recorder: dict) -> None:
        self._recorder = recorder

    def insert(self, *, calendarId, body, **kwargs):  # noqa: N803 (GCal API kwarg name)
        self._recorder["body"] = body
        self._recorder["insert_kwargs"] = kwargs
        self._recorder["last_op"] = "insert"
        return self

    def patch(self, *, calendarId, eventId, body):  # noqa: N803 (GCal API kwarg names)
        self._recorder["patch_event_id"] = eventId
        self._recorder["patch_body"] = body
        self._recorder["last_op"] = "patch"
        return self

    def execute(self):
        if self._recorder.get("last_op") == "patch":
            return {}
        event = {"id": "evt_123"}
        # Mirror real GCal: hangoutLink is only returned when a conference was
        # requested (conferenceDataVersion=1 + conferenceData.createRequest).
        if self._recorder.get("insert_kwargs", {}).get("conferenceDataVersion") == 1:
            event["hangoutLink"] = MEET_LINK
        return event


class _FakeService:
    def __init__(self, recorder: dict) -> None:
        self._events = _FakeEvents(recorder)

    def events(self):
        return self._events


async def _seed(db, *, video_enabled: bool) -> tuple[ServiceCatalogItem, Provider, Integration]:
    settings_json = {"booking_mode": "calendar"}
    if video_enabled:
        settings_json["video_meeting_enabled"] = True
    biz = Business(
        id=BIZ_ID,
        name="Test Legal",
        timezone="America/Los_Angeles",
        vertical="legal",
        plan="standard",
        settings_json=settings_json,
    )
    db.add(biz)
    svc = ServiceCatalogItem(
        id=uuid.uuid4(), business_id=BIZ_ID, name="Consultation", duration_min=60
    )
    db.add(svc)
    prov = Provider(id=uuid.uuid4(), business_id=BIZ_ID, name="Dana", skills_json=[])
    db.add(prov)
    await db.flush()
    for wd in range(0, 5):
        db.add(
            ProviderAvailability(
                id=uuid.uuid4(),
                provider_id=prov.id,
                weekday=wd,
                start_time=time(8, 0),
                end_time=time(18, 0),
            )
        )
    integration = Integration(
        id=uuid.uuid4(),
        business_id=BIZ_ID,
        provider="google_calendar",
        access_token="fake-access",
        refresh_token="fake-refresh",
    )
    db.add(integration)
    await db.flush()
    return svc, prov, integration


def _next_monday_10am_pt() -> datetime:
    today = datetime.now(tz=PT).date()
    days_til_mon = (0 - today.weekday()) % 7 or 7
    mon = today + timedelta(days=days_til_mon)
    local = datetime.combine(mon, time(10, 0), tzinfo=PT)
    return local.astimezone(timezone.utc)


def _payload(svc, prov, start) -> BookingPayload:
    return BookingPayload(
        business_id=BIZ_ID,
        service_id=svc.id,
        provider_id=prov.id,
        customer_id=None,
        lead_id=None,
        start_time=start,
        end_time=start + timedelta(hours=1),
    )


# ── _extract_meeting_url ─────────────────────────────────────────────────────


def test_extract_meeting_url_prefers_hangout_link():
    assert _extract_meeting_url({"hangoutLink": MEET_LINK}) == MEET_LINK


def test_extract_meeting_url_falls_back_to_entry_point():
    event = {
        "conferenceData": {
            "entryPoints": [
                {"entryPointType": "phone", "uri": "tel:+1-555-0100"},
                {"entryPointType": "video", "uri": MEET_LINK},
            ]
        }
    }
    assert _extract_meeting_url(event) == MEET_LINK


def test_extract_meeting_url_none_when_absent():
    assert _extract_meeting_url({"id": "evt_123"}) is None


# ── business_video_meeting_enabled accessor ──────────────────────────────────


@pytest.mark.parametrize(
    "settings_json, expected",
    [
        (None, False),
        ({}, False),
        ({"video_meeting_enabled": False}, False),
        ({"video_meeting_enabled": True}, True),
        ({"video_meeting_enabled": 1}, True),
    ],
)
def test_business_video_meeting_enabled(settings_json, expected):
    biz = Business(
        id=uuid.uuid4(),
        name="Test",
        timezone="America/Los_Angeles",
        vertical="legal",
        settings_json=settings_json,
    )
    assert business_video_meeting_enabled(biz) is expected


def test_business_video_meeting_enabled_none_business():
    assert business_video_meeting_enabled(None) is False


# ── create_booking conference behavior ───────────────────────────────────────


async def test_create_booking_with_video_enabled_attaches_meet(db, monkeypatch):
    svc, prov, integration = await _seed(db, video_enabled=True)
    recorder: dict = {}
    monkeypatch.setattr(
        "app.adapters.booking.google_calendar._build_service",
        lambda _integration: _FakeService(recorder),
    )
    adapter = GoogleCalendarAdapter(db, BIZ_ID, integration)

    start = _next_monday_10am_pt()
    res = await adapter.create_booking(_payload(svc, prov, start))

    # conferenceDataVersion must be sent and the body must carry a createRequest.
    assert recorder["insert_kwargs"].get("conferenceDataVersion") == 1
    create_req = recorder["body"]["conferenceData"]["createRequest"]
    assert create_req["conferenceSolutionKey"]["type"] == "hangoutsMeet"
    assert create_req["requestId"]

    booking = await db.get(Booking, res.booking_id)
    assert booking.meeting_url == MEET_LINK
    assert booking.sync_status == "synced"
    assert booking.external_system == "google_calendar"


async def _insert_errored_booking(db, svc, prov, *, external_booking_id=None) -> Booking:
    start = _next_monday_10am_pt()
    booking = Booking(
        id=uuid.uuid4(),
        business_id=BIZ_ID,
        service_id=svc.id,
        provider_id=prov.id,
        start_time=start,
        end_time=start + timedelta(hours=1),
        status="scheduled",
        external_system="google_calendar",
        external_booking_id=external_booking_id,
        sync_status="error",
        sync_error_reason="Google Calendar disconnected — reconnect to sync this booking.",
    )
    db.add(booking)
    await db.flush()
    return booking


async def test_resync_creates_event_for_errored_booking(db, monkeypatch):
    svc, prov, integration = await _seed(db, video_enabled=False)
    recorder: dict = {}
    monkeypatch.setattr(
        "app.adapters.booking.google_calendar._build_service",
        lambda _integration: _FakeService(recorder),
    )
    booking = await _insert_errored_booking(db, svc, prov)
    adapter = GoogleCalendarAdapter(db, BIZ_ID, integration)

    await adapter.resync_booking(booking.id)

    assert recorder["last_op"] == "insert"
    refreshed = await db.get(Booking, booking.id)
    assert refreshed.external_booking_id == "evt_123"
    assert refreshed.sync_status == "synced"
    assert refreshed.sync_error_reason is None


async def test_resync_patches_when_event_already_exists(db, monkeypatch):
    svc, prov, integration = await _seed(db, video_enabled=False)
    recorder: dict = {}
    monkeypatch.setattr(
        "app.adapters.booking.google_calendar._build_service",
        lambda _integration: _FakeService(recorder),
    )
    # A booking that already has a GCal event must be patched, not re-created
    # (re-creating would leave a duplicate event on the calendar).
    booking = await _insert_errored_booking(db, svc, prov, external_booking_id="evt_existing")
    adapter = GoogleCalendarAdapter(db, BIZ_ID, integration)

    await adapter.resync_booking(booking.id)

    assert recorder["last_op"] == "patch"
    assert recorder["patch_event_id"] == "evt_existing"
    refreshed = await db.get(Booking, booking.id)
    assert refreshed.external_booking_id == "evt_existing"
    assert refreshed.sync_status == "synced"


async def test_create_booking_with_video_disabled_no_conference(db, monkeypatch):
    svc, prov, integration = await _seed(db, video_enabled=False)
    recorder: dict = {}
    monkeypatch.setattr(
        "app.adapters.booking.google_calendar._build_service",
        lambda _integration: _FakeService(recorder),
    )
    adapter = GoogleCalendarAdapter(db, BIZ_ID, integration)

    start = _next_monday_10am_pt()
    res = await adapter.create_booking(_payload(svc, prov, start))

    assert "conferenceDataVersion" not in recorder["insert_kwargs"]
    assert "conferenceData" not in recorder["body"]

    booking = await db.get(Booking, res.booking_id)
    assert booking.meeting_url is None
    assert booking.sync_status == "synced"
