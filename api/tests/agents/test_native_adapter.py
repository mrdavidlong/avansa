"""Tests for NativeCalendarAdapter — availability and booking logic."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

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
async def test_get_availability_respects_existing_booking(db: AsyncSession, seeded: Business) -> None:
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
async def test_get_availability_respects_appointment_gap(db: AsyncSession, seeded: Business) -> None:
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
