"""Tests for NativeCalendarAdapter — availability and booking logic."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

import app.agents.adapters.native as native_adapter_module
from app.agents.adapters import AvailabilityRequest, BookingPayload, NativeCalendarAdapter
from app.models import (
    Booking,
    Business,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
)

# The product default buffer is now 0; this fixture sets it explicitly so the
# buffer assertions below remain meaningful.
APPOINTMENT_GAP_MIN = 20

BUSINESS_ID = uuid.uuid4()
SERVICE_ID = uuid.uuid4()
PROVIDER_ID = uuid.uuid4()


@pytest_asyncio.fixture
async def seeded(db: AsyncSession):
    """Seed a business with one provider (Mon–Fri 9–17) and one service (60 min)."""
    biz = Business(
        id=BUSINESS_ID,
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="starter",
        settings_json={"appointment_gap_min": APPOINTMENT_GAP_MIN},
    )
    db.add(biz)

    svc = ServiceCatalogItem(
        id=SERVICE_ID,
        business_id=BUSINESS_ID,
        name="AC Tune-Up",
        duration_min=60,
        price_range_min=129,
        price_range_max=179,
        intake_schema_json={},
        resources_required_json={},
    )
    db.add(svc)

    provider = Provider(
        id=PROVIDER_ID,
        business_id=BUSINESS_ID,
        name="Mike",
        skills_json=[],
    )
    db.add(provider)

    # Mon–Fri 09:00–17:00
    for weekday in range(5):
        db.add(
            ProviderAvailability(
                provider_id=PROVIDER_ID,
                weekday=weekday,
                start_time=time(9, 0),
                end_time=time(17, 0),
            )
        )

    await db.flush()
    return biz


@pytest.mark.asyncio
async def test_get_availability_returns_slots(db: AsyncSession, seeded: Business) -> None:
    """Adapter returns slots within provider hours on a Monday."""
    # Find a Monday within the next 14 days.
    today = date.today()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    monday = today + timedelta(days=days_until_monday)

    adapter = NativeCalendarAdapter(db)
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=str(BUSINESS_ID),
            service_id=str(SERVICE_ID),
            date_range_start=monday,
            date_range_end=monday,
        )
    )

    assert len(slots) > 0
    for slot in slots:
        assert slot.duration_min == 60
        assert slot.provider_id == str(PROVIDER_ID)
        # Slot must fit within the provider's 9–17 window (UTC offset applied).
        assert slot.end > slot.start


@pytest.mark.asyncio
async def test_get_availability_respects_request_limit(db: AsyncSession, seeded: Business) -> None:
    """Adapter stops after the requested number of bookable slots."""
    today = date.today()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    monday = today + timedelta(days=days_until_monday)

    adapter = NativeCalendarAdapter(db)
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=str(BUSINESS_ID),
            service_id=str(SERVICE_ID),
            date_range_start=monday,
            date_range_end=monday + timedelta(days=4),
            limit=6,
        )
    )

    assert len(slots) == 6


@pytest.mark.asyncio
async def test_get_availability_respects_existing_booking(
    db: AsyncSession, seeded: Business
) -> None:
    """Slots that overlap an existing booking are excluded."""
    import pytz

    today = date.today()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    monday = today + timedelta(days=days_until_monday)

    tz = pytz.timezone("America/Los_Angeles")
    booked_start = tz.localize(datetime.combine(monday, time(10, 0))).astimezone(timezone.utc)
    booked_end = booked_start + timedelta(hours=1)

    # Place a booking for 10:00–11:00 on Monday.
    db.add(
        Booking(
            business_id=BUSINESS_ID,
            service_id=SERVICE_ID,
            provider_id=PROVIDER_ID,
            start_time=booked_start,
            end_time=booked_end,
            status="scheduled",
            sync_status="pending",
        )
    )
    await db.flush()

    adapter = NativeCalendarAdapter(db)
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=str(BUSINESS_ID),
            service_id=str(SERVICE_ID),
            date_range_start=monday,
            date_range_end=monday,
        )
    )

    # None of the returned slots should overlap 10:00–11:00.
    for slot in slots:
        overlaps = slot.start < booked_end and slot.end > booked_start
        assert not overlaps, f"Slot {slot.label()} overlaps existing booking"


@pytest.mark.asyncio
async def test_get_availability_respects_appointment_gap(
    db: AsyncSession, seeded: Business
) -> None:
    """Availability should not offer slots that booking creation would reject."""
    import pytz

    today = date.today()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    monday = today + timedelta(days=days_until_monday)

    tz = pytz.timezone("America/Los_Angeles")
    booked_start = tz.localize(datetime.combine(monday, time(10, 0))).astimezone(timezone.utc)
    booked_end = booked_start + timedelta(hours=1)

    db.add(
        Booking(
            business_id=BUSINESS_ID,
            service_id=SERVICE_ID,
            provider_id=PROVIDER_ID,
            start_time=booked_start,
            end_time=booked_end,
            status="scheduled",
            sync_status="pending",
        )
    )
    await db.flush()

    adapter = NativeCalendarAdapter(db)
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=str(BUSINESS_ID),
            service_id=str(SERVICE_ID),
            date_range_start=monday,
            date_range_end=monday,
        )
    )

    buffer = timedelta(minutes=APPOINTMENT_GAP_MIN)
    busy_start = booked_start - buffer
    busy_end = booked_end + buffer
    for slot in slots:
        assert not (slot.start < busy_end and slot.end > busy_start), (
            f"Slot {slot.label()} overlaps appointment gap around existing booking"
        )


@pytest.mark.asyncio
async def test_get_availability_pads_the_lead_time_from_now(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for BACKLOG.md #9: a slot starting a few minutes from now used
    to be offered as long as it was technically in the future — no padding from
    "now" itself, only between existing bookings. Seed a business open all day
    both today and tomorrow (today's actual weekday, whatever day the suite
    runs on, plus tomorrow's — so a suite run near midnight still has slots
    left to find rather than hitting the unrelated end-of-day edge already
    documented in BACKLOG.md) and assert every returned slot respects the same
    appointment_gap padding already enforced around bookings, with the
    earliest one landing right at that boundary.
    """
    import pytz

    # Deliberately large: without the fix, the worst-case coincidental gap
    # between "now" and the next 30-min grid slot (crossing the day-end/day-
    # start boundary) is at most ~1h, so a 3h gap fails deterministically
    # pre-fix regardless of what time of day the suite runs.
    gap_min = 180
    biz_id, provider_id, service_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db.add(
        Business(
            id=biz_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="starter",
            settings_json={"appointment_gap_min": gap_min},
        )
    )
    db.add(
        ServiceCatalogItem(id=service_id, business_id=biz_id, name="AC Tune-Up", duration_min=60)
    )
    db.add(Provider(id=provider_id, business_id=biz_id, name="Mike", skills_json=[]))
    # "Today" in the business's timezone, which is how the adapter reads the
    # date range. date.today() is the machine's date, and from 00:00 to 07:00
    # UTC it is already tomorrow in UTC (CI) but still today in Los Angeles.
    tz = pytz.timezone("America/Los_Angeles")
    today = datetime.now(tz).date()
    tomorrow = today + timedelta(days=1)

    # Freeze "now" at mid-morning on today's real date. With the real clock the
    # final assertion depended on when CI ran: after ~19:30 local, now + gap
    # lands too late for a 60-min slot to fit before 23:59, so the first slot
    # is midnight — over an hour past the boundary. 10:07 also keeps the
    # boundary (13:07) off the 30-min grid, so the earliest slot (13:30) must
    # be strictly after it and within 30 minutes.
    frozen_now = tz.localize(datetime.combine(today, time(10, 7))).astimezone(timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return frozen_now if tz is None else frozen_now.astimezone(tz)

    monkeypatch.setattr(native_adapter_module, "datetime", FrozenDatetime)
    for weekday in {today.weekday(), tomorrow.weekday()}:
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=weekday,
                start_time=time(0, 0),
                end_time=time(23, 59),
            )
        )
    await db.flush()

    adapter = NativeCalendarAdapter(db)
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=str(biz_id),
            service_id=str(service_id),
            date_range_start=today,
            date_range_end=tomorrow,
        )
    )

    earliest_bookable = frozen_now + timedelta(minutes=gap_min)
    assert slots, "expected at least one slot in the next day"
    for slot in slots:
        assert slot.start > earliest_bookable, (
            f"Slot {slot.start.astimezone(tz)} starts inside the {gap_min}min lead-time "
            f"window from now ({earliest_bookable.astimezone(tz)})"
        )
    # The earliest slot must land on the next 30-min grid line at/after the
    # boundary, not merely "somewhere in the future" — proves the padding is
    # exactly enforced, not coincidentally satisfied by a wide-open window.
    earliest_slot = min(slots, key=lambda s: s.start)
    assert earliest_slot.start - earliest_bookable < timedelta(minutes=30)


@pytest.mark.asyncio
async def test_get_availability_no_slots_on_sunday(db: AsyncSession, seeded: Business) -> None:
    """Provider has no Sunday availability — adapter returns empty list."""
    today = date.today()
    days_until_sunday = (6 - today.weekday()) % 7 or 7
    sunday = today + timedelta(days=days_until_sunday)

    adapter = NativeCalendarAdapter(db)
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=str(BUSINESS_ID),
            service_id=str(SERVICE_ID),
            date_range_start=sunday,
            date_range_end=sunday,
        )
    )
    assert slots == []


@pytest.mark.asyncio
async def test_create_booking_inserts_row(db: AsyncSession, seeded: Business) -> None:
    """create_booking inserts a Booking row and returns its ID."""
    import pytz
    from sqlalchemy import select

    tz = pytz.timezone("America/Los_Angeles")
    today = date.today()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    monday = today + timedelta(days=days_until_monday)

    start = tz.localize(datetime.combine(monday, time(9, 0))).astimezone(timezone.utc)
    end = start + timedelta(hours=1)

    adapter = NativeCalendarAdapter(db)
    result = await adapter.create_booking(
        BookingPayload(
            business_id=str(BUSINESS_ID),
            lead_id=None,
            customer_id=None,
            service_id=str(SERVICE_ID),
            provider_id=str(PROVIDER_ID),
            start=start,
            end=end,
        )
    )

    assert result.booking_id
    assert result.sync_status == "synced"

    # Verify the row exists in DB.
    row = await db.get(Booking, uuid.UUID(result.booking_id))
    assert row is not None
    assert row.status == "scheduled"
    assert row.external_system == "native"
    assert row.sync_status == "synced"
    assert row.business_id == BUSINESS_ID
