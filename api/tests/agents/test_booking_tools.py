"""Tests for booking agent tools."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.booking_tools import (
    _parse_date_preference,
    cancel_booking,
    create_booking,
    get_availability,
    reschedule_booking,
)
from app.models import (
    Booking,
    Business,
    Conversation,
    Integration,
    Lead,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
)

pytestmark = pytest.mark.asyncio


async def test_parse_next_weekday_uses_nearest_upcoming_day() -> None:
    start, end = _parse_date_preference("next Thursday")

    assert start == end
    assert start.weekday() == 3
    assert 1 <= (start - date.today()).days <= 7


async def test_parse_misheard_today_phrase_uses_today() -> None:
    today = date(2026, 5, 16)

    assert _parse_date_preference("good day", today=today) == (today, today)


async def test_parse_unclear_date_returns_none() -> None:
    assert _parse_date_preference("sometime maybe") is None


async def test_get_availability_lists_unavailable_weekend_day(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Mike Patterson",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=5,
            start_time=time(9, 0),
            end_time=time(13, 0),
        )
    )
    await db.flush()

    today = date.today()
    days_to_sat = (5 - today.weekday()) % 7 or 7
    sunday = today + timedelta(days=days_to_sat + 1)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": "this weekend",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "Only the slots listed below are currently bookable" in result
    assert "Saturday" in result
    assert "Friday" not in result
    assert f"No slots are available on {sunday.strftime('%A %B %-d')}" not in result
    assert "Sunday" not in "\n".join(
        line for line in result.splitlines() if line.strip().startswith(("1.", "2.", "3.", "4.", "5.", "6."))
    )


async def test_get_availability_does_not_mention_today_when_not_requested(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    tomorrow = date.today() + timedelta(days=1)

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="AC Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Mike Patterson",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=tomorrow.weekday(),
            start_time=time(9, 0),
            end_time=time(12, 0),
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "AC Repair",
                "date_preference": date.today().isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert f"No slots are available on {date.today().strftime('%A %B %-d')}." not in result
    assert "Here are the next available slots:" in result
    assert tomorrow.strftime("%A %B %-d") in result


async def test_get_availability_offers_next_slots_when_requested_day_is_empty(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    tomorrow = date.today() + timedelta(days=1)

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="AC Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Mike Patterson",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=tomorrow.weekday(),
            start_time=time(9, 0),
            end_time=time(12, 0),
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "AC Repair",
                "date_preference": "today",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert f"No slots are available on {date.today().strftime('%A %B %-d')}." in result
    assert "Here are the next available slots:" in result
    assert tomorrow.strftime("%A %B %-d") in result
    assert "provider_id=" in result
    assert "start_time=" in result


async def test_get_availability_hides_duplicate_provider_times(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    service_id = uuid.uuid4()
    provider_a_id = uuid.uuid4()
    provider_b_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add_all(
        [
            Provider(
                id=provider_a_id,
                business_id=business_id,
                name="Carlos Reyes",
                skills_json=[],
            ),
            Provider(
                id=provider_b_id,
                business_id=business_id,
                name="Mike Patterson",
                skills_json=[],
            ),
        ]
    )
    db.add_all(
        [
            ProviderAvailability(
                provider_id=provider_a_id,
                weekday=target_day.weekday(),
                start_time=time(8, 0),
                end_time=time(10, 0),
            ),
            ProviderAvailability(
                provider_id=provider_b_id,
                weekday=target_day.weekday(),
                start_time=time(8, 0),
                end_time=time(10, 0),
            ),
        ]
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": target_day.isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    slot_lines = [
        line
        for line in result.splitlines()
        if line.strip().startswith(("1.", "2."))
    ]
    assert len(slot_lines) == 2
    assert sum("8:00 AM" in line for line in slot_lines) == 1
    assert sum("8:30 AM" in line for line in slot_lines) == 1


async def test_get_availability_persists_last_offered_slots(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    service_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Carlos Reyes",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
            start_time=time(8, 0),
            end_time=time(10, 0),
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": target_day.isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "Wednesday" in result or target_day.strftime("%A") in result

    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    offered_slots = conversation.state_json["last_offered_slots"]
    assert offered_slots[0]["service_name"] == "Furnace Repair"
    assert offered_slots[0]["provider"] == "Carlos Reyes"
    assert offered_slots[0]["provider_id"] == str(provider_id)
    assert offered_slots[0]["start_time"].endswith("+00:00")


async def test_get_availability_uses_last_offered_slots_as_more_times_cursor(
    db: AsyncSession,
) -> None:
    import pytz

    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    service_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)
    local_tz = pytz.timezone("America/Los_Angeles")

    previous_start_times = [
        local_tz.localize(datetime.combine(target_day, time(hour, minute))).astimezone(timezone.utc)
        for hour, minute in [(8, 0), (8, 30), (9, 0), (9, 30), (10, 0), (10, 30)]
    ]

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
            state_json={
                "last_offered_slots": [
                    {
                        "label": "previous",
                        "service_name": "Furnace Repair",
                        "provider": "Carlos Reyes",
                        "provider_id": str(provider_id),
                        "start_time": start.isoformat(),
                        "end_time": (start + timedelta(minutes=90)).isoformat(),
                        "local_date": target_day.isoformat(),
                        "local_start_time": start.astimezone(local_tz).strftime("%-I:%M %p"),
                        "local_end_time": (start + timedelta(minutes=90)).astimezone(local_tz).strftime("%-I:%M %p"),
                    }
                    for start in previous_start_times
                ]
            },
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Carlos Reyes",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
            start_time=time(8, 0),
            end_time=time(18, 0),
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": target_day.isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "8:00 AM" not in result
    assert "10:30 AM" not in result
    assert "11:00 AM" in result
    assert "11:30 AM" in result


async def test_get_availability_honors_afternoon_preference(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Carlos Reyes",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
            start_time=time(8, 0),
            end_time=time(18, 0),
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"{target_day.isoformat()} afternoon",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    slot_lines = [
        line
        for line in result.splitlines()
        if line.strip().startswith(("1.", "2.", "3.", "4.", "5.", "6."))
    ]
    assert slot_lines
    assert all(("AM" not in line or "12:" in line) for line in slot_lines)
    assert any("1:00 PM" in line or "12:00 PM" in line for line in slot_lines)


async def test_create_booking_uses_conversation_lead_when_argument_is_stale(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    current_lead_id = uuid.uuid4()
    stale_lead_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Mike Patterson",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=3,
            start_time=time(8, 0),
            end_time=time(17, 0),
        )
    )
    db.add(
        Lead(
            id=stale_lead_id,
            business_id=business_id,
            stage="new",
            service_id=service_id,
        )
    )
    db.add(
        Lead(
            id=current_lead_id,
            business_id=business_id,
            stage="new",
            service_id=service_id,
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            lead_id=current_lead_id,
            channel="phone",
            status="open",
            external_thread_id="call_test",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await create_booking.ainvoke(
            {
                "lead_id": str(stale_lead_id),
                "provider_id": str(provider_id),
                "service_type": "Furnace Repair",
                "start_time": datetime(2026, 5, 21, 20, 0, tzinfo=timezone.utc).isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "Booking confirmed" in result

    booking = (await db.execute(select(Booking))).scalar_one()
    assert booking.lead_id == current_lead_id

    current_lead = await db.get(Lead, current_lead_id)
    stale_lead = await db.get(Lead, stale_lead_id)
    assert current_lead is not None
    assert stale_lead is not None
    assert current_lead.stage == "booked"
    assert stale_lead.stage == "new"


async def test_create_booking_rejects_time_outside_provider_availability(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    lead_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Mike Patterson",
            skills_json=[],
        )
    )
    # Monday only. Sunday should not be bookable.
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=0,
            start_time=time(8, 0),
            end_time=time(17, 0),
        )
    )
    db.add(
        Lead(
            id=lead_id,
            business_id=business_id,
            stage="new",
            service_id=service_id,
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            lead_id=lead_id,
            channel="phone",
            status="open",
            external_thread_id="call_test",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await create_booking.ainvoke(
            {
                "lead_id": str(lead_id),
                "provider_id": str(provider_id),
                "service_type": "Furnace Repair",
                # Sunday May 17, 2026 at 10:00 AM PDT.
                "start_time": datetime(2026, 5, 17, 17, 0, tzinfo=timezone.utc).isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "not currently available" in result
    bookings = (await db.execute(select(Booking))).scalars().all()
    assert bookings == []


async def test_create_booking_uses_native_adapter_without_google_integration(
    db: AsyncSession,
) -> None:
    """Without a google_calendar integration row, bookings must land as external_system='native'."""
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    lead_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    db.add(Business(id=business_id, name="Test HVAC", timezone="America/Los_Angeles", vertical="hvac", plan="standard"))
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="Furnace Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike", skills_json=[]))
    db.add(ProviderAvailability(provider_id=provider_id, weekday=3, start_time=time(8, 0), end_time=time(17, 0)))
    db.add(Lead(id=lead_id, business_id=business_id, stage="new", service_id=service_id))
    db.add(Conversation(id=conversation_id, business_id=business_id, lead_id=lead_id, channel="chat", status="open"))
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await create_booking.ainvoke({
            "lead_id": str(lead_id),
            "provider_id": str(provider_id),
            "service_type": "Furnace Repair",
            "start_time": datetime(2026, 5, 21, 20, 0, tzinfo=timezone.utc).isoformat(),
        })
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "Booking confirmed" in result
    booking = (await db.execute(select(Booking))).scalar_one()
    assert booking.external_system == "native"


async def test_create_booking_routes_to_google_calendar_when_integration_exists(
    db: AsyncSession,
) -> None:
    """With a google_calendar Integration row, create_booking must use GoogleCalendarAdapter
    and stamp external_system='google_calendar' with the GCal event ID on the booking row."""
    from unittest.mock import MagicMock, patch

    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    lead_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    db.add(Business(id=business_id, name="Test HVAC", timezone="America/Los_Angeles", vertical="hvac", plan="standard"))
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="Furnace Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike", skills_json=[]))
    db.add(ProviderAvailability(provider_id=provider_id, weekday=3, start_time=time(8, 0), end_time=time(17, 0)))
    db.add(Lead(id=lead_id, business_id=business_id, stage="new", service_id=service_id))
    db.add(Conversation(id=conversation_id, business_id=business_id, lead_id=lead_id, channel="chat", status="open"))
    db.add(Integration(
        business_id=business_id,
        provider="google_calendar",
        access_token="fake-token",
        refresh_token="fake-refresh",
    ))
    await db.flush()

    mock_service = MagicMock()
    mock_service.events.return_value.insert.return_value.execute.return_value = {"id": "gcal-event-123"}

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        with patch("app.adapters.booking.google_calendar._build_service", return_value=mock_service):
            result = await create_booking.ainvoke({
                "lead_id": str(lead_id),
                "provider_id": str(provider_id),
                "service_type": "Furnace Repair",
                "start_time": datetime(2026, 5, 21, 20, 0, tzinfo=timezone.utc).isoformat(),
            })
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "Booking confirmed" in result
    booking = (await db.execute(select(Booking))).scalar_one()
    assert booking.external_system == "google_calendar"
    assert booking.external_booking_id == "gcal-event-123"
    assert booking.sync_status == "synced"


async def _seed_lead_with_booking(
    db: AsyncSession,
    booking_start: datetime,
    booking_end: datetime,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    """Return (business_id, lead_id, provider_id, booking_id) for a seeded fixture.

    Provider availability spans the whole work day Monday–Friday so the
    rescheduled slot in the reschedule test (an arbitrary weekday slot) won't
    collide with availability gaps inside the adapter.
    """
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    lead_id = uuid.uuid4()
    booking_id = uuid.uuid4()

    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            id=service_id,
            business_id=business_id,
            name="Furnace Repair",
            duration_min=90,
        )
    )
    db.add(
        Provider(
            id=provider_id,
            business_id=business_id,
            name="Mike Patterson",
            skills_json=[],
        )
    )
    for weekday in range(5):
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=weekday,
                start_time=time(8, 0),
                end_time=time(17, 0),
            )
        )
    db.add(Lead(id=lead_id, business_id=business_id, stage="booked", service_id=service_id))
    db.add(
        Booking(
            id=booking_id,
            business_id=business_id,
            lead_id=lead_id,
            service_id=service_id,
            provider_id=provider_id,
            start_time=booking_start,
            end_time=booking_end,
            status="scheduled",
        )
    )
    await db.flush()
    return business_id, lead_id, provider_id, booking_id


async def test_reschedule_booking_updates_existing_row(db: AsyncSession) -> None:
    """The customer's existing booking is updated in place — no duplicate row."""
    original_start = datetime(2026, 5, 27, 16, 0, tzinfo=timezone.utc)  # Wed 9 AM PDT
    original_end = original_start + timedelta(minutes=90)
    business_id, lead_id, _provider_id, booking_id = await _seed_lead_with_booking(
        db, original_start, original_end
    )

    new_start = datetime(2026, 5, 26, 21, 0, tzinfo=timezone.utc)  # Tue 2 PM PDT

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await reschedule_booking.ainvoke(
            {"lead_id": str(lead_id), "new_start_time": new_start.isoformat()}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "rescheduled" in result.lower()

    bookings = (await db.execute(select(Booking))).scalars().all()
    assert len(bookings) == 1, "Reschedule must not create a duplicate booking row"
    assert bookings[0].id == booking_id
    assert bookings[0].start_time.replace(tzinfo=timezone.utc) == new_start
    # Duration preserved (90 minutes).
    assert (bookings[0].end_time - bookings[0].start_time) == timedelta(minutes=90)


async def test_reschedule_returns_error_when_no_active_booking(db: AsyncSession) -> None:
    """If the lead has no scheduled booking, the tool returns a helpful error."""
    business_id = uuid.uuid4()
    lead_id = uuid.uuid4()
    db.add(
        Business(
            id=business_id,
            name="Test HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    db.add(Lead(id=lead_id, business_id=business_id, stage="new"))
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await reschedule_booking.ainvoke(
            {
                "lead_id": str(lead_id),
                "new_start_time": datetime(2026, 5, 26, 21, 0, tzinfo=timezone.utc).isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "no active booking" in result.lower()


async def test_cancel_booking_marks_existing_as_cancelled(db: AsyncSession) -> None:
    start = datetime(2026, 5, 27, 16, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=90)
    business_id, lead_id, _provider_id, booking_id = await _seed_lead_with_booking(
        db, start, end
    )

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await cancel_booking.ainvoke(
            {"lead_id": str(lead_id), "reason": "customer changed mind"}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "cancelled" in result.lower()
    booking = await db.get(Booking, booking_id)
    assert booking is not None
    assert booking.status == "cancelled"
