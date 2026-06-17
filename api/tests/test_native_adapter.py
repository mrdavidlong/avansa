"""Tests for NativeCalendarAdapter — availability + booking mutations."""

from __future__ import annotations

import uuid
import zoneinfo
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

import pytest

from app.adapters.booking import (
    AvailabilityRequest,
    BookingPayload,
    NativeCalendarAdapter,
    OverlapError,
    ReschedulePayload,
)
from app.models import (
    Booking,
    Business,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
)

pytestmark = pytest.mark.asyncio

# The product default buffer is now 0; these tests exercise buffering, so the
# seeded business sets this explicitly via settings_json.appointment_gap_min.
APPOINTMENT_GAP_MIN = 20


PT = zoneinfo.ZoneInfo("America/Los_Angeles")
# Note: avoid all-numeric UUIDs in SQLite tests — aiosqlite parses them as
# floats when materializing rows. Any UUID with at least one hex letter is fine.
BIZ_ID = uuid.UUID("b00b0001-1111-4111-8111-111111111111")


@dataclass
class World:
    business_id: uuid.UUID
    service_id: uuid.UUID
    provider_id: uuid.UUID
    provider2_id: uuid.UUID


async def _seed(db) -> World:
    biz = Business(
        id=BIZ_ID,
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={"appointment_gap_min": APPOINTMENT_GAP_MIN},
    )
    db.add(biz)
    svc = ServiceCatalogItem(
        id=uuid.uuid4(),
        business_id=BIZ_ID,
        name="AC Tune-Up",
        duration_min=60,
    )
    db.add(svc)
    prov = Provider(
        id=uuid.uuid4(), business_id=BIZ_ID, name="Mike", skills_json=["ac"]
    )
    prov2 = Provider(
        id=uuid.uuid4(), business_id=BIZ_ID, name="Carlos", skills_json=["ac"]
    )
    db.add_all([prov, prov2])
    await db.flush()

    # Mon–Fri 8a–6p PT for both providers
    for pid in (prov.id, prov2.id):
        for wd in range(0, 5):
            db.add(
                ProviderAvailability(
                    id=uuid.uuid4(),
                    provider_id=pid,
                    weekday=wd,
                    start_time=time(8, 0),
                    end_time=time(18, 0),
                )
            )
    await db.flush()
    return World(BIZ_ID, svc.id, prov.id, prov2.id)


def _next_monday_8am_pt() -> datetime:
    """8am PT on the next Monday from today, in UTC. Stable anchor for tests."""
    today = datetime.now(tz=PT).date()
    days_til_mon = (0 - today.weekday()) % 7 or 7
    mon = today + timedelta(days=days_til_mon)
    local = datetime.combine(mon, time(8, 0), tzinfo=PT)
    return local.astimezone(timezone.utc)


def _payload(w: World, *, provider_id, start, end, **overrides) -> BookingPayload:
    base = dict(
        business_id=w.business_id,
        service_id=w.service_id,
        provider_id=provider_id,
        customer_id=None,
        lead_id=None,
        start_time=start,
        end_time=end,
    )
    base.update(overrides)
    return BookingPayload(**base)


# ── Bookings: create / overlap / buffer ─────────────────────────────────────


async def test_create_booking_happy_path(db):
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    start = mon_8 + timedelta(hours=2)  # Mon 10am PT
    end = start + timedelta(hours=1)

    res = await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=start, end=end)
    )
    booking = await db.get(Booking, res.booking_id)
    assert booking is not None
    assert booking.status == "scheduled"
    assert booking.external_system == "native"
    assert booking.provider_id == w.provider_id


async def test_create_booking_overlap_rejected(db):
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    start = mon_8 + timedelta(hours=2)
    end = start + timedelta(hours=1)

    await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=start, end=end)
    )

    # Same provider, fully overlapping
    with pytest.raises(OverlapError):
        await adapter.create_booking(
            _payload(
                w,
                provider_id=w.provider_id,
                start=start + timedelta(minutes=15),
                end=end + timedelta(minutes=15),
            )
        )


async def test_create_booking_appointment_gap_enforced(db):
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    start = mon_8 + timedelta(hours=2)  # 10am
    end = start + timedelta(hours=1)  # 11am
    await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=start, end=end)
    )

    buffer = timedelta(minutes=APPOINTMENT_GAP_MIN)

    # 15-min gap after the first booking is inside the buffer — rejected
    with pytest.raises(OverlapError):
        await adapter.create_booking(
            _payload(
                w,
                provider_id=w.provider_id,
                start=end + timedelta(minutes=15),
                end=end + timedelta(minutes=15) + timedelta(hours=1),
            )
        )

    # Exact buffer (20 min after) is OK — half-open overlap semantics
    ok_start = end + buffer
    res = await adapter.create_booking(
        _payload(
            w,
            provider_id=w.provider_id,
            start=ok_start,
            end=ok_start + timedelta(hours=1),
        )
    )
    assert res.booking_id is not None


async def test_create_booking_different_provider_ok(db):
    """Appointment gap applies per provider — Carlos can book during Mike's slot."""
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    start = mon_8 + timedelta(hours=2)
    end = start + timedelta(hours=1)
    await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=start, end=end)
    )

    # Same slot, different provider — should succeed
    res = await adapter.create_booking(
        _payload(w, provider_id=w.provider2_id, start=start, end=end)
    )
    assert res.booking_id is not None


# ── Reschedule / cancel ─────────────────────────────────────────────────────


async def test_reschedule_overlap_rejected(db):
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    # Mike has two bookings at 10am and 2pm
    early = mon_8 + timedelta(hours=2)
    late = mon_8 + timedelta(hours=6)
    res_a = await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=early, end=early + timedelta(hours=1))
    )
    await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=late, end=late + timedelta(hours=1))
    )

    # Try to move the 10am booking on top of the 2pm one
    with pytest.raises(OverlapError):
        await adapter.reschedule_booking(
            res_a.booking_id,
            ReschedulePayload(start_time=late, end_time=late + timedelta(hours=1)),
        )


async def test_cancel_then_rebook_succeeds(db):
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    start = mon_8 + timedelta(hours=2)
    end = start + timedelta(hours=1)
    res = await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=start, end=end)
    )

    await adapter.cancel_booking(res.booking_id, reason="customer ask")

    # Cancelled booking should not block a new one
    res2 = await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=start, end=end)
    )
    assert res2.booking_id != res.booking_id


# ── Availability ────────────────────────────────────────────────────────────


async def test_availability_respects_provider_availability(db):
    """Saturday is not in provider_availability — expect no slots."""
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    saturday = mon_8 - timedelta(days=2)  # the Saturday before next Monday
    sunday = mon_8 - timedelta(days=1)

    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=w.business_id,
            service_id=w.service_id,
            date_from=saturday,
            date_to=sunday + timedelta(days=1),
        )
    )
    assert slots == []


async def test_availability_respects_business_hours(db):
    """No slots before 8a PT or whose end goes past 6p PT."""
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=w.business_id,
            service_id=w.service_id,
            date_from=mon_8,
            date_to=mon_8 + timedelta(days=1),
            provider_id=w.provider_id,
        )
    )
    assert slots, "expected slots on a Monday"
    for s in slots:
        local_start = s.start_time.astimezone(PT)
        local_end = s.end_time.astimezone(PT)
        assert local_start.time() >= time(8, 0)
        assert local_end.time() <= time(18, 0)


async def test_availability_respects_existing_bookings(db):
    """No slot may overlap an existing non-cancelled booking for the provider."""
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    booked_start = mon_8 + timedelta(hours=2)  # 10a
    booked_end = booked_start + timedelta(hours=1)  # 11a
    await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=booked_start, end=booked_end)
    )

    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=w.business_id,
            service_id=w.service_id,
            date_from=mon_8,
            date_to=mon_8 + timedelta(days=1),
            provider_id=w.provider_id,
        )
    )
    for s in slots:
        assert not (
            s.start_time < booked_end and s.end_time > booked_start
        ), f"slot {s.start_time}–{s.end_time} overlaps existing booking"


async def test_availability_appointment_gap_enforced(db):
    """No slot may fall within ±20 min of an existing booking for the provider."""
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)

    mon_8 = _next_monday_8am_pt()
    booked_start = mon_8 + timedelta(hours=2)  # 10a
    booked_end = booked_start + timedelta(hours=1)  # 11a
    await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=booked_start, end=booked_end)
    )

    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=w.business_id,
            service_id=w.service_id,
            date_from=mon_8,
            date_to=mon_8 + timedelta(days=1),
            provider_id=w.provider_id,
        )
    )
    buffer = timedelta(minutes=APPOINTMENT_GAP_MIN)
    busy_start = booked_start - buffer  # 9:40
    busy_end = booked_end + buffer  # 11:20
    for s in slots:
        assert not (s.start_time < busy_end and s.end_time > busy_start), (
            f"slot {s.start_time}–{s.end_time} sits inside appointment gap "
            f"[{busy_start}, {busy_end}]"
        )

    # Sanity: the first slot after the buffer (11:30 PT, the next 30-min
    # increment past busy_end=11:20) must be in the response.
    first_after_buffer_pt = (booked_end + timedelta(minutes=30)).astimezone(PT)
    expected_local_time = first_after_buffer_pt.time()
    assert any(s.start_time.astimezone(PT).time() == expected_local_time for s in slots), (
        f"expected a slot starting at {expected_local_time} PT (first 30-min "
        f"increment past the buffer window)"
    )


async def test_availability_filters_by_provider(db):
    w = await _seed(db)
    adapter = NativeCalendarAdapter(db, w.business_id)
    mon_8 = _next_monday_8am_pt()
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=w.business_id,
            service_id=w.service_id,
            date_from=mon_8,
            date_to=mon_8 + timedelta(days=1),
            provider_id=w.provider_id,
        )
    )
    assert slots
    assert all(s.provider_id == w.provider_id for s in slots)


async def test_availability_other_business_isolated(db):
    """Cross-tenant isolation: another business's data must not surface."""
    w = await _seed(db)

    other_biz_id = uuid.UUID("c0c0c0c0-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    other_biz = Business(
        id=other_biz_id,
        name="Other Co",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(other_biz)
    other_provider = Provider(
        id=uuid.uuid4(), business_id=other_biz_id, name="X", skills_json=[]
    )
    db.add(other_provider)
    await db.flush()

    adapter = NativeCalendarAdapter(db, other_biz_id)
    mon_8 = _next_monday_8am_pt()
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=other_biz_id,
            service_id=w.service_id,  # belongs to BIZ_ID, not other_biz
            date_from=mon_8,
            date_to=mon_8 + timedelta(days=1),
        )
    )
    # Service belongs to the wrong business — adapter must return empty
    assert slots == []


async def test_appointment_gap_per_business_zero_allows_back_to_back(db):
    """With the default 0 buffer, a provider can be booked with no gap."""
    w = await _seed(db)
    biz = await db.get(Business, w.business_id)
    biz.settings_json = {**biz.settings_json, "appointment_gap_min": 0}
    await db.flush()

    adapter = NativeCalendarAdapter(db, w.business_id)
    mon_8 = _next_monday_8am_pt()
    start = mon_8 + timedelta(hours=2)  # 10am
    end = start + timedelta(hours=1)  # 11am
    await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=start, end=end)
    )

    # Immediately adjacent (11am) must succeed when there's no appointment gap.
    res = await adapter.create_booking(
        _payload(w, provider_id=w.provider_id, start=end, end=end + timedelta(hours=1))
    )
    assert res.booking_id is not None


async def test_business_appointment_gap_min_reader():
    """Reader returns the configured value, clamping invalid/negative to default."""
    from app.models import DEFAULT_APPOINTMENT_GAP_MIN, business_appointment_gap_min

    assert DEFAULT_APPOINTMENT_GAP_MIN == 0
    assert business_appointment_gap_min(None) == DEFAULT_APPOINTMENT_GAP_MIN

    b = Business(name="x", timezone="UTC", vertical="hvac", settings_json={})
    assert business_appointment_gap_min(b) == DEFAULT_APPOINTMENT_GAP_MIN  # unset → default
    b.settings_json = {"appointment_gap_min": 30}
    assert business_appointment_gap_min(b) == 30
    b.settings_json = {"appointment_gap_min": 0}
    assert business_appointment_gap_min(b) == 0
    b.settings_json = {"appointment_gap_min": -5}  # negative → default
    assert business_appointment_gap_min(b) == DEFAULT_APPOINTMENT_GAP_MIN
    b.settings_json = {"appointment_gap_min": True}  # bool is not a valid count
    assert business_appointment_gap_min(b) == DEFAULT_APPOINTMENT_GAP_MIN
