"""Tests for booking agent tools."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest
import pytz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.booking_tools import (
    _exact_time_preference,
    _is_earliest_time_intent,
    _is_latest_time_intent,
    _parse_date_preference,
    _relative_time_direction,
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
    ToolLog,
)

pytestmark = pytest.mark.asyncio


def _future_local_utc(
    local_hour: int,
    *,
    weekday: int | None = None,
    days_ahead: int = 7,
    tz: str = "America/Los_Angeles",
) -> datetime:
    """Return a UTC datetime `days_ahead`+ days out at `local_hour` local time.

    If `weekday` is given (Mon=0…Sun=6), roll forward to the next matching
    weekday so callers that also seed ProviderAvailability(weekday=...) stay
    aligned. Using a date relative to today keeps booking tests in the future as
    real time advances — get_availability filters out slots in the past, so
    hardcoded calendar dates silently rot into zero-availability failures.
    """
    import pytz

    local_tz = pytz.timezone(tz)
    d = date.today() + timedelta(days=days_ahead)
    if weekday is not None:
        while d.weekday() != weekday:
            d += timedelta(days=1)
    return local_tz.localize(datetime.combine(d, time(local_hour, 0))).astimezone(timezone.utc)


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


@pytest.mark.parametrize(
    ("preference", "expected_range", "expected_direction"),
    [
        # Wednesday 2026-09-30 is "today"; Thursday is 10-01.
        ("later than Thursday October 1", (date(2026, 10, 2), date(2026, 10, 8)), None),
        ("after Thursday", (date(2026, 10, 2), date(2026, 10, 8)), None),
        ("any day after tomorrow", (date(2026, 10, 2), date(2026, 10, 8)), None),
        # Clock-time anchors keep their old meaning.
        ("after 3pm", None, "after"),
        ("later than 2pm on Friday", (date(2026, 10, 2), date(2026, 10, 2)), "after"),
        ("a little later", None, "after"),
    ],
)
async def test_parse_later_than_a_day_starts_the_next_day(
    preference: str,
    expected_range: tuple[date, date] | None,
    expected_direction: str | None,
) -> None:
    """Regression (calendar_reschedule eval): "later than Thursday" parsed as
    Thursday itself, so a customer moving to a later day was re-offered the
    same day (even the same slot). A day anchor now means the days after it."""
    today = date(2026, 9, 30)
    assert _parse_date_preference(preference, today=today) == expected_range
    assert _relative_time_direction(preference) == expected_direction


async def test_parse_exact_time_preference() -> None:
    assert _exact_time_preference("do you have 4pm?") == time(16, 0)
    assert _exact_time_preference("June 22 at 4:30 PM") == time(16, 30)
    assert _exact_time_preference("Monday June 22") is None


async def test_detect_latest_time_intent() -> None:
    assert _is_latest_time_intent("what's the latest available on that day?")
    assert _is_latest_time_intent("last slot next Tuesday")
    assert not _is_latest_time_intent("do you have 4pm?")


async def test_detect_earliest_time_intent() -> None:
    assert _is_earliest_time_intent("what's the earliest time?")
    assert _is_earliest_time_intent("first available next Tuesday")
    assert not _is_earliest_time_intent("do you have 4pm?")


async def test_detect_relative_time_direction() -> None:
    assert _relative_time_direction("what other times close to 5pm?") == "near"
    assert _relative_time_direction("how about a little earlier?") == "before"
    assert _relative_time_direction("anything a little later?") == "after"


async def test_relative_time_direction_matches_whole_words_only() -> None:
    """Time-of-day bands must not be read as relative phrases (BACKLOG #18).

    "afternoon" contains "after"; substring matching tagged it relative_direction
    ="after", which then inherited the previous turn's anchor time.
    """
    assert _relative_time_direction("Wednesday afternoon") is None
    assert _relative_time_direction("tomorrow afternoons") is None
    assert _relative_time_direction("this morning") is None
    assert _relative_time_direction("this evening") is None
    # Genuine relative phrases still match as whole words.
    assert _relative_time_direction("anything after 3pm?") == "after"
    assert _relative_time_direction("after that") == "after"
    assert _relative_time_direction("before noon") == "before"
    assert _relative_time_direction("something nearby 4pm") == "near"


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

    assert "Only offer or book times this tool has returned" in result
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
    # "Today" must be resolved in the business's own timezone, not the test
    # runner's wall clock (UTC on GitHub Actions) — get_availability resolves
    # "today" via the business timezone (booking_tools.py:713), so a run
    # between UTC 00:00-07:00 (5pm-midnight Pacific) sees a different calendar
    # date than the business does, and `date.today() + 1 day` then lands on
    # the wrong weekday for the seeded availability. Regression: failed in CI
    # at 2026-09-28T05:25 UTC (= 2026-09-27 22:25 PT), squarely in that window.
    import pytz

    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    local_tz = pytz.timezone("America/Los_Angeles")
    today = datetime.now(local_tz).date()
    tomorrow = today + timedelta(days=1)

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

    assert f"No slots are available on {today.strftime('%A %B %-d')}." in result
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
        # "more options" intent must trigger the cursor — earlier offered slots
        # are skipped, only later ones returned.
        result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"more options {target_day.isoformat()}",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "8:00 AM" not in result
    assert "10:30 AM" not in result
    assert "11:00 AM" in result
    # Second option is spread across what's left of the day, not the next 30 minutes.
    assert "2:00 PM" in result


async def test_get_availability_does_not_cursor_without_more_times_intent(
    db: AsyncSession,
) -> None:
    """A same-day re-call with a bare date phrase must NOT skip earlier slots.

    Regression: previously, any second call with the same service/date triggered
    the cursor, hiding slots the customer was actively trying to pick (e.g. they
    say "2pm" and the agent re-calls get_availability with date_preference="today"
    — earlier slots like 2:00 PM should still appear).
    """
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

    # Earlier offered slots must still be reachable on a same-day re-call without
    # explicit "more/later" intent.
    assert "8:00 AM" in result


async def test_get_availability_auto_excludes_lead_own_booking(
    db: AsyncSession,
) -> None:
    """When a conversation lead already has a scheduled booking, it must be
    auto-excluded from overlap — otherwise the customer can never reschedule
    onto a time that overlaps with their current appointment. The agent does
    NOT need to pass for_reschedule; auto-detect handles it.
    """
    import pytz

    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    service_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    lead_id = uuid.uuid4()
    booking_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)
    local_tz = pytz.timezone("America/Los_Angeles")

    # Booking 1:00 PM - 2:30 PM on target_day. Without exclusion this would
    # block any slot from 12:40 PM (with 20-min appointment gap) through 2:50 PM.
    booking_start_utc = local_tz.localize(
        datetime.combine(target_day, time(13, 0))
    ).astimezone(timezone.utc)
    booking_end_utc = booking_start_utc + timedelta(minutes=90)

    db.add(Business(id=business_id, name="Test HVAC", timezone="America/Los_Angeles", vertical="hvac", plan="standard"))
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="AC Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    # Window 12 PM - 6 PM: the 1-2:30 PM booking blocks 12:00-2:30 PM slots,
    # leaving 3:00 PM+ free. So without for_reschedule we get later-only slots
    # (no "1:00 PM" / "2:00 PM" in labels). With for_reschedule those earlier
    # times reappear. Wide enough that the fallback-to-next-week path doesn't
    # trigger (which would return next week's free slots and pollute assertions).
    db.add(ProviderAvailability(provider_id=provider_id, weekday=target_day.weekday(), start_time=time(12, 0), end_time=time(18, 0)))
    db.add(Lead(id=lead_id, business_id=business_id, stage="booked", service_id=service_id))
    db.add(Booking(
        id=booking_id,
        business_id=business_id,
        lead_id=lead_id,
        service_id=service_id,
        provider_id=provider_id,
        start_time=booking_start_utc,
        end_time=booking_end_utc,
        status="scheduled",
    ))
    db.add(Conversation(
        id=conversation_id,
        business_id=business_id,
        lead_id=lead_id,
        channel="chat",
        status="open",
    ))
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        # No conversation context — the booking is unknown to the request,
        # so its time blocks any overlapping slot (1:00-2:30 PM zone).
        no_context_result = await get_availability.ainvoke({
            "service_type": "AC Repair",
            "date_preference": target_day.isoformat(),
        })

        # With conversation context (lead has the booking) — auto-excluded
        # from overlap. for_reschedule is NOT passed; auto-detect alone is
        # enough.
        token_conv = current_conversation_id.set(str(conversation_id))
        try:
            with_context_result = await get_availability.ainvoke({
                "service_type": "AC Repair",
                "date_preference": target_day.isoformat(),
            })
        finally:
            current_conversation_id.reset(token_conv)
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "1:00 PM" not in no_context_result
    assert "2:00 PM" not in no_context_result
    # Nearby times (which overlap with the current booking) reappear once the
    # booking is auto-excluded from the overlap check.
    assert "2:00 PM" in with_context_result
    # But the customer's EXACT current slot (1:00 PM start) must still be
    # hidden — no point offering them the time they're trying to move away from.
    with_context_slot_lines = [
        line
        for line in with_context_result.splitlines()
        if line.strip().startswith(("1.", "2.", "3.", "4.", "5.", "6."))
    ]
    assert with_context_slot_lines
    assert all("1:00 PM to" not in line for line in with_context_slot_lines), (
        f"current 1:00 PM slot must be hidden: {with_context_slot_lines}"
    )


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
    assert len(slot_lines) == 2
    assert all(("AM" not in line or "12:" in line) for line in slot_lines)
    assert any("1:00 PM" in line or "12:00 PM" in line for line in slot_lines)


async def test_get_availability_afternoon_does_not_inherit_earlier_anchor_time(
    db: AsyncSession,
) -> None:
    """"afternoon" must not be read as the relative phrase "after".

    Regression (BACKLOG #18): _relative_time_direction did plain substring tests,
    so "after" matched inside "afternoon" and every afternoon request was tagged
    relative_direction="after". Harmless alone, but a truthy direction makes the
    turn inherit the *previous* turn's anchor clock time, so this two-turn
    sequence silently dropped the early-afternoon slots:

        "anything around 2pm?"  →  ...  →  "what about <day> afternoon?"

    inherited local_start_time=14:00 and kept only slots strictly after 2:00 PM.
    The single-turn test above passes either way — the bug needs a prior intent.
    """
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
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
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
            # What an earlier "anything around 2pm?" turn leaves behind.
            state_json={
                "last_availability_intent": {
                    "service_name": "Furnace Repair",
                    "date_preference": "around 2pm",
                    "local_start_time": "14:00:00",
                    "relative_direction": "near",
                }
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
                "date_preference": f"{target_day.isoformat()} afternoon",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    slot_lines = [
        line
        for line in result.splitlines()
        if line.strip().startswith(("1.", "2.", "3.", "4.", "5.", "6."))
    ]
    # The afternoon window starts at 12:00, so an early-afternoon slot must
    # survive. Under the bug the earliest offered slot was after 2:00 PM.
    assert any("12:00 PM" in line or "1:00 PM" in line for line in slot_lines), (
        f"early-afternoon slots were filtered out by an inherited anchor: {slot_lines}"
    )


async def test_get_availability_default_date_request_returns_two_options(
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
                "date_preference": target_day.isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    slot_lines = [
        line
        for line in result.splitlines()
        if line.strip().startswith(("1.", "2.", "3."))
    ]
    assert len(slot_lines) == 2
    # Earliest first, then an option from a different part of the day. Two adjacent
    # 30-minute starts would imply the rest of the day is taken.
    assert "8:00 AM to 9:30 AM" in result
    assert "8:30 AM to 10:00 AM" not in result
    assert "12:30 PM to 2:00 PM" in result
    # ...and the response has to own up to the times it isn't showing.
    assert "Showing 2 of 18 open times" in result


async def test_get_availability_pending_morning_window_carries_to_next_date(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)
    while target_day.weekday() != 0:
        target_day += timedelta(days=1)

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
            channel="web",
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
            end_time=time(18, 0),
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        unclear_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": "morning?",
            }
        )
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

    assert "couldn't tell which date" in unclear_result
    slot_lines = [
        line
        for line in result.splitlines()
        if line.strip().startswith(("1.", "2.", "3."))
    ]
    assert len(slot_lines) == 2
    assert "8:00 AM to 9:30 AM" in result
    assert "10:00 AM to 11:30 AM" in result
    # The carried-over morning window still holds — nothing from the afternoon.
    assert "12:00 PM" not in result


async def test_get_availability_honors_exact_time_preference_past_first_page(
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
            start_time=time(6, 0),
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
                "date_preference": f"{target_day.isoformat()} 4pm",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "4:00 PM to 5:30 PM" in result
    assert "10:30 AM to 12:00 PM" not in result


async def test_get_availability_latest_that_day_uses_last_offered_date(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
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
            name="Mike Patterson",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
            start_time=time(6, 0),
            end_time=time(18, 0),
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="latest_that_day",
            state_json={
                "last_offered_slots": [
                    {
                        "label": f"{target_day.strftime('%A %B %-d')}, 8:00 AM to 9:30 AM",
                        "service_name": "Furnace Repair",
                        "provider": "Mike Patterson",
                        "provider_id": str(provider_id),
                        "start_time": "2026-06-23T15:00:00+00:00",
                        "end_time": "2026-06-23T16:30:00+00:00",
                        "local_date": target_day.isoformat(),
                        "local_start_time": "8:00 AM",
                        "local_end_time": "9:30 AM",
                    }
                ]
            },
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
                "date_preference": "what's the latest available on that day?",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "4:30 PM to 6:00 PM" in result
    assert "8:00 AM to 9:30 AM" not in result


async def test_get_availability_carries_latest_intent_to_new_day(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    monday = date.today() + timedelta(days=7)
    while monday.weekday() != 0:
        monday += timedelta(days=1)
    tuesday = monday + timedelta(days=1)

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
    for day in (monday, tuesday):
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=day.weekday(),
                start_time=time(6, 0),
                end_time=time(18, 0),
            )
        )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="latest_new_day",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        first_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"latest on {monday.isoformat()}",
            }
        )
        second_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": tuesday.isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "4:30 PM to 6:00 PM" in first_result
    assert "4:30 PM to 6:00 PM" in second_result
    assert "10:30 AM to 12:00 PM" not in second_result


async def test_get_availability_new_time_window_overrides_carried_latest_intent(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    monday = date.today() + timedelta(days=7)
    while monday.weekday() != 0:
        monday += timedelta(days=1)
    tuesday = monday + timedelta(days=1)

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
    for day in (monday, tuesday):
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=day.weekday(),
                start_time=time(6, 0),
                end_time=time(18, 0),
            )
        )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="latest_new_window",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        first_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"latest on {monday.isoformat()}",
            }
        )
        second_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"{tuesday.isoformat()} morning",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "4:30 PM to 6:00 PM" in first_result
    assert "6:00 AM to 7:30 AM" in second_result
    assert "4:30 PM to 6:00 PM" not in second_result


async def test_get_availability_bare_earliest_uses_last_discussed_day(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    tuesday = date.today() + timedelta(days=7)
    while tuesday.weekday() != 1:
        tuesday += timedelta(days=1)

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
            weekday=tuesday.weekday(),
            start_time=time(6, 0),
            end_time=time(18, 0),
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="earliest_last_day",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        latest_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"latest on {tuesday.isoformat()}",
            }
        )
        earliest_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": "how about earliest time?",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "4:30 PM to 6:00 PM" in latest_result
    assert "6:00 AM to 7:30 AM" in earliest_result
    assert "2:00 PM to 3:30 PM" not in earliest_result
    assert "4:30 PM to 6:00 PM" not in earliest_result


async def test_get_availability_earliest_sorts_across_providers_before_limiting(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    mike_id = uuid.uuid4()
    carlos_id = uuid.uuid4()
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
    # Add Mike first to exercise provider-order bias: his first slot is later
    # than Carlos's, but earliest must still return Carlos at 9:00.
    db.add(Provider(id=mike_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    db.add(Provider(id=carlos_id, business_id=business_id, name="Carlos Reyes", skills_json=[]))
    db.add(
        ProviderAvailability(
            provider_id=mike_id,
            weekday=target_day.weekday(),
            start_time=time(9, 30),
            end_time=time(18, 0),
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=carlos_id,
            weekday=target_day.weekday(),
            start_time=time(9, 0),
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
                "date_preference": f"earliest on {target_day.isoformat()}",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    first_slot_line = next(
        line for line in result.splitlines() if line.strip().startswith("1.")
    )
    assert "9:00 AM to 10:30 AM with Carlos Reyes" in first_slot_line


async def test_get_availability_latest_sorts_across_providers_before_limiting(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    mike_id = uuid.uuid4()
    carlos_id = uuid.uuid4()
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
    # Add Mike first to exercise provider-order bias in the opposite direction:
    # Carlos has the later slot, so latest must not stop after Mike's day.
    db.add(Provider(id=mike_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    db.add(Provider(id=carlos_id, business_id=business_id, name="Carlos Reyes", skills_json=[]))
    db.add(
        ProviderAvailability(
            provider_id=mike_id,
            weekday=target_day.weekday(),
            start_time=time(8, 0),
            end_time=time(18, 0),
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=carlos_id,
            weekday=target_day.weekday(),
            start_time=time(8, 0),
            end_time=time(18, 30),
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"latest on {target_day.isoformat()}",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    first_slot_line = next(
        line for line in result.splitlines() if line.strip().startswith("1.")
    )
    assert "5:00 PM to 6:30 PM with Carlos Reyes" in first_slot_line


async def test_get_availability_bare_exact_time_uses_last_discussed_day(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    wednesday = date.today() + timedelta(days=7)
    while wednesday.weekday() != 2:
        wednesday += timedelta(days=1)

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
            weekday=wednesday.weekday(),
            start_time=time(8, 0),
            end_time=time(18, 30),
        )
    )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="exact_time_last_day",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        first_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": wednesday.isoformat(),
            }
        )
        second_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": "how about 5pm?",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "8:00 AM to 9:30 AM" in first_result
    assert "5:00 PM to 6:30 PM" in second_result
    assert "couldn't tell which date" not in second_result.lower()


async def test_get_availability_around_time_returns_nearest_slot(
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
            name="Mike Patterson",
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
                "date_preference": f"{target_day.isoformat()} around 5pm",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "4:30 PM to 6:00 PM" in result
    assert "8:00 AM to 9:30 AM" not in result


async def test_get_availability_around_time_returns_exact_before_and_after(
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
            name="Mike Patterson",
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
                "date_preference": f"{target_day.isoformat()} around 2pm",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    slot_lines = [
        line
        for line in result.splitlines()
        if line.strip().startswith(("1.", "2.", "3.", "4."))
    ]
    assert len(slot_lines) == 3
    assert "Around/close-to request: present every numbered slot below" in result
    assert "2:00 PM to 3:30 PM" in slot_lines[0]
    assert any("1:30 PM to 3:00 PM" in line for line in slot_lines)
    assert any("2:30 PM to 4:00 PM" in line for line in slot_lines)
    assert all("1:00 PM to 2:30 PM" not in line for line in slot_lines)
    assert all("3:00 PM to 4:30 PM" not in line for line in slot_lines)


async def test_get_availability_little_earlier_than_explicit_time_returns_nearby_slot(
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
            name="Mike Patterson",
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
                "date_preference": f"{target_day.isoformat()} a little earlier than 5pm",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    first_slot_line = next(
        line for line in result.splitlines() if line.strip().startswith("1.")
    )
    slot_lines = [
        line
        for line in result.splitlines()
        if line.strip().startswith(("1.", "2.", "3."))
    ]
    assert len(slot_lines) == 2
    assert "4:30 PM to 6:00 PM" in first_slot_line
    assert any("4:00 PM to 5:30 PM" in line for line in slot_lines)
    assert "8:00 AM to 9:30 AM" not in result


async def test_get_availability_close_to_time_uses_previous_anchor_after_failed_exact(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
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
            name="Mike Patterson",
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
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="close_to_anchor",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        unavailable_exact = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"{target_day.isoformat()} 5pm",
            }
        )
        close_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": "what other times close to that?",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "No open slots found" in unavailable_exact
    assert "4:30 PM to 6:00 PM" in close_result
    assert "8:00 AM to 9:30 AM" not in close_result


async def test_get_availability_close_to_explicit_time_uses_last_failed_date(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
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
            name="Mike Patterson",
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
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="close_to_explicit_anchor",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        unavailable_exact = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"{target_day.isoformat()} 5pm",
            }
        )
        close_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": "what other times close to 5pm?",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "No open slots found" in unavailable_exact
    assert "couldn't tell which date" not in close_result.lower()
    assert "4:30 PM to 6:00 PM" in close_result
    assert "8:00 AM to 9:30 AM" not in close_result


async def test_get_availability_little_earlier_uses_previous_time_anchor(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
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
            name="Mike Patterson",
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
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="little_earlier_anchor",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        unavailable_exact = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"{target_day.isoformat()} 5pm",
            }
        )
        earlier_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": "how about a little earlier?",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "No open slots found" in unavailable_exact
    slot_lines = [
        line
        for line in earlier_result.splitlines()
        if line.strip().startswith(("1.", "2.", "3."))
    ]
    assert len(slot_lines) == 2
    assert "4:30 PM to 6:00 PM" in earlier_result
    assert "4:00 PM to 5:30 PM" in earlier_result
    assert "9:30 AM to 11:00 AM" not in earlier_result


async def test_get_availability_little_later_uses_previous_time_anchor(
    db: AsyncSession,
) -> None:
    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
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
            name="Mike Patterson",
            skills_json=[],
        )
    )
    db.add(
        ProviderAvailability(
            provider_id=provider_id,
            weekday=target_day.weekday(),
            start_time=time(8, 0),
            end_time=time(20, 30),
        )
    )
    # Block exactly 5:00 PM so the follow-up has to search just after it.
    # Also block the next matching weekday at 5:00 PM so the next-week fallback
    # cannot overwrite the original failed-date anchor.
    local_tz = __import__("pytz").timezone("America/Los_Angeles")
    for booked_day in (target_day, target_day + timedelta(days=7)):
        booked_start = local_tz.localize(datetime.combine(booked_day, time(17, 0))).astimezone(timezone.utc)
        db.add(
            Booking(
                business_id=business_id,
                service_id=service_id,
                provider_id=provider_id,
                start_time=booked_start,
                end_time=booked_start + timedelta(minutes=90),
                status="scheduled",
            )
        )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="web",
            status="open",
            external_thread_id="little_later_anchor",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        unavailable_exact = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": f"{target_day.isoformat()} 5pm",
            }
        )
        later_result = await get_availability.ainvoke(
            {
                "service_type": "Furnace Repair",
                "date_preference": "how about a little later?",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "No open slots found" in unavailable_exact
    slot_lines = [
        line
        for line in later_result.splitlines()
        if line.strip().startswith(("1.", "2.", "3."))
    ]
    assert len(slot_lines) == 2
    assert "6:30 PM to 8:00 PM" in later_result
    assert "7:00 PM to 8:30 PM" in later_result
    assert "8:00 AM to 9:30 AM" not in later_result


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
                "start_time": _future_local_utc(13, weekday=3).isoformat(),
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
            "start_time": _future_local_utc(13, weekday=3).isoformat(),
        })
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "Booking confirmed" in result
    # Regression (eval finding F3): nothing sends the customer a confirmation,
    # so the tool must not tell the model one is coming.
    assert "confirmation will be sent" not in result
    assert "do not tell them one is coming" in result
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
                "start_time": _future_local_utc(13, weekday=3).isoformat(),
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
    original_start = _future_local_utc(9, weekday=2)  # a future Wednesday 9 AM local
    original_end = original_start + timedelta(minutes=90)
    business_id, lead_id, provider_id, booking_id = await _seed_lead_with_booking(
        db, original_start, original_end
    )

    new_start = _future_local_utc(14, weekday=1)  # a future Tuesday 2 PM local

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
    # The technician is named even when unchanged, so the agent can't name the wrong one.
    provider = await db.get(Provider, provider_id)
    assert provider is not None
    assert f"with {provider.name}" in result

    bookings = (await db.execute(select(Booking))).scalars().all()
    assert len(bookings) == 1, "Reschedule must not create a duplicate booking row"
    assert bookings[0].id == booking_id
    assert bookings[0].start_time.replace(tzinfo=timezone.utc) == new_start
    # Duration preserved (90 minutes).
    assert (bookings[0].end_time - bookings[0].start_time) == timedelta(minutes=90)


async def test_create_booking_refuses_when_lead_has_active_booking(db: AsyncSession) -> None:
    """create_booking must refuse if the lead already has an active scheduled
    booking — otherwise the agent's "should-have-rescheduled" bug produces
    duplicate calendar rows. Agent should be told to use reschedule_booking.
    """
    original_start = datetime(2026, 5, 27, 16, 0, tzinfo=timezone.utc)  # Wed 9 AM PDT
    original_end = original_start + timedelta(minutes=90)
    business_id, lead_id, provider_id, booking_id = await _seed_lead_with_booking(
        db, original_start, original_end
    )

    # Try to create a second booking on Tue 2 PM PDT.
    new_start = datetime(2026, 5, 26, 21, 0, tzinfo=timezone.utc)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await create_booking.ainvoke({
            "lead_id": str(lead_id),
            "provider_id": str(provider_id),
            "service_type": "Furnace Repair",
            "start_time": new_start.isoformat(),
        })
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "already has an active appointment" in result.lower()
    assert "reschedule_booking" in result
    # Original booking untouched, no duplicate row created.
    bookings = (await db.execute(select(Booking))).scalars().all()
    assert len(bookings) == 1
    assert bookings[0].id == booking_id
    assert bookings[0].start_time.replace(tzinfo=timezone.utc) == original_start


async def test_reschedule_rejects_time_outside_provider_availability(db: AsyncSession) -> None:
    """Rescheduling to a time outside the provider's working hours must fail.

    Regression: previously reschedule only checked overlap with other bookings,
    so e.g. moving a Saturday booking to 3 PM when the provider works
    Saturday 9 AM-1 PM would silently succeed.
    """
    original_start = datetime(2026, 5, 27, 16, 0, tzinfo=timezone.utc)  # Wed 9 AM PDT
    original_end = original_start + timedelta(minutes=90)
    business_id, lead_id, _provider_id, booking_id = await _seed_lead_with_booking(
        db, original_start, original_end
    )

    # Saturday 3 PM PDT = 22:00 UTC. Provider has no Saturday availability in
    # the fixture (Mon–Fri only), so this must be rejected.
    new_start = datetime(2026, 5, 30, 22, 0, tzinfo=timezone.utc)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await reschedule_booking.ainvoke(
            {"lead_id": str(lead_id), "new_start_time": new_start.isoformat()}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert "not available" in result.lower()
    # Booking must be untouched.
    booking = await db.get(Booking, booking_id)
    assert booking is not None
    assert booking.start_time.replace(tzinfo=timezone.utc) == original_start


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


async def test_reschedule_booking_falls_back_when_agent_passes_booking_id(
    db: AsyncSession,
) -> None:
    """Regression: the agent often confuses booking_id with lead_id (because
    earlier create_booking responses used to surface the booking UUID in their
    confirmation string). When that happens — well-formed UUID, no matching
    lead — reschedule_booking must fall back to the conversation's actual
    lead instead of bailing with "no active booking found".

    Uses a date six months out so the slot doesn't drift into the past and
    get filtered out by the "now_utc" guard in NativeCalendarAdapter.
    """
    # Pick a Wed/Tue pair far enough in the future that the existing-as-of-test
    # year/month numbers won't be in the past for years.
    base_year = max(datetime.now(timezone.utc).year + 1, 2027)
    original_start = datetime(base_year, 1, 6, 16, 0, tzinfo=timezone.utc)  # Wed 8 AM PST
    new_start = datetime(base_year, 1, 5, 21, 0, tzinfo=timezone.utc)  # Tue 1 PM PST
    original_end = original_start + timedelta(minutes=90)
    business_id, lead_id, _provider_id, booking_id = await _seed_lead_with_booking(
        db, original_start, original_end
    )

    conversation_id = uuid.uuid4()
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            lead_id=lead_id,
            channel="web_chat",
            status="open",
            external_thread_id="chat_test",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        # Agent passes the booking_id where the tool expects the lead_id —
        # this is the exact failure mode observed in production today.
        result = await reschedule_booking.ainvoke(
            {"lead_id": str(booking_id), "new_start_time": new_start.isoformat()}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "rescheduled" in result.lower()
    bookings = (await db.execute(select(Booking))).scalars().all()
    assert len(bookings) == 1, "Fallback path must update in place, not duplicate"
    assert bookings[0].id == booking_id
    assert bookings[0].start_time.replace(tzinfo=timezone.utc) == new_start


async def test_cancel_booking_falls_back_when_agent_passes_booking_id(
    db: AsyncSession,
) -> None:
    """Same booking_id-as-lead_id fallback as reschedule, applied to cancel."""
    start = datetime(2026, 5, 27, 16, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=90)
    business_id, lead_id, _provider_id, booking_id = await _seed_lead_with_booking(
        db, start, end
    )

    conversation_id = uuid.uuid4()
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            lead_id=lead_id,
            channel="web_chat",
            status="open",
            external_thread_id="chat_test",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await cancel_booking.ainvoke(
            {"lead_id": str(booking_id), "reason": "customer changed mind"}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "cancelled" in result.lower()
    booking = await db.get(Booking, booking_id)
    assert booking is not None
    assert booking.status == "cancelled"


async def test_google_calendar_sync_event_metadata_patches_description(
    db: AsyncSession,
) -> None:
    """sync_event_metadata must re-pull the lead's conversation_summary and
    patch the GCal event so end-of-call summary regeneration shows up on the
    calendar event (voice flow: messages don't reach the DB until after the
    in-call booking has already synced to Google Calendar)."""
    from unittest.mock import MagicMock, patch

    from app.adapters.booking.google_calendar import GoogleCalendarAdapter

    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    lead_id = uuid.uuid4()
    booking_id = uuid.uuid4()

    db.add(Business(id=business_id, name="Test HVAC", timezone="America/Los_Angeles", vertical="hvac", plan="standard"))
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="Furnace Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike", skills_json=[]))
    db.add(Lead(
        id=lead_id,
        business_id=business_id,
        stage="booked",
        service_id=service_id,
        conversation_summary="Customer reported no heat upstairs; booked Mike for furnace diagnostic.",
    ))
    db.add(Booking(
        id=booking_id,
        business_id=business_id,
        lead_id=lead_id,
        service_id=service_id,
        provider_id=provider_id,
        start_time=datetime(2026, 5, 27, 16, 0, tzinfo=timezone.utc),
        end_time=datetime(2026, 5, 27, 17, 30, tzinfo=timezone.utc),
        status="scheduled",
        external_system="google_calendar",
        external_booking_id="gcal-event-abc",
        sync_status="synced",
    ))
    integration = Integration(
        business_id=business_id,
        provider="google_calendar",
        access_token="fake-token",
        refresh_token="fake-refresh",
    )
    db.add(integration)
    await db.flush()

    mock_service = MagicMock()
    patch_call = mock_service.events.return_value.patch
    patch_call.return_value.execute.return_value = {"id": "gcal-event-abc"}

    with patch("app.adapters.booking.google_calendar._build_service", return_value=mock_service):
        adapter = GoogleCalendarAdapter(db, business_id, integration)
        ok = await adapter.sync_event_metadata(booking_id)

    assert ok is True
    patch_call.assert_called_once()
    kwargs = patch_call.call_args.kwargs
    assert kwargs["eventId"] == "gcal-event-abc"
    assert "Customer reported no heat upstairs" in kwargs["body"]["description"]
    assert "--- Summary ---" in kwargs["body"]["description"]


async def test_google_calendar_create_marks_booking_errored_with_reason_when_token_revoked(
    db: AsyncSession,
) -> None:
    """When the refresh token is revoked, create_booking must keep the booking
    visible as ``google_calendar`` / ``error`` with a human-readable
    ``sync_error_reason`` — the owner needs to see that this appointment
    didn't make it to their calendar (PRD §11 trust). The dead Integration
    row is dropped so future bookings route to native, and pre-existing
    bookings are left alone."""
    from unittest.mock import patch

    from google.auth.exceptions import RefreshError
    from sqlalchemy import select as _select

    from app.adapters.booking.base import BookingPayload
    from app.adapters.booking.google_calendar import GoogleCalendarAdapter, TOKEN_REVOKED_REASON

    business_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    service_id = uuid.uuid4()
    lead_id = uuid.uuid4()

    db.add(Business(id=business_id, name="Test HVAC", timezone="America/Los_Angeles", vertical="hvac", plan="standard"))
    db.add(ServiceCatalogItem(id=service_id, business_id=business_id, name="Furnace Repair", duration_min=90))
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike", skills_json=[]))
    db.add(Lead(id=lead_id, business_id=business_id, stage="new", service_id=service_id))
    # Previously synced booking — the GCal event for it still exists on
    # Google's side, so we must NOT silently re-label it to native.
    prior_synced = Booking(
        business_id=business_id,
        lead_id=lead_id,
        service_id=service_id,
        provider_id=provider_id,
        start_time=datetime(2026, 5, 27, 16, 0, tzinfo=timezone.utc),
        end_time=datetime(2026, 5, 27, 17, 30, tzinfo=timezone.utc),
        status="scheduled",
        external_system="google_calendar",
        external_booking_id="gcal-event-prior",
        sync_status="synced",
    )
    db.add(prior_synced)
    integration = Integration(
        business_id=business_id,
        provider="google_calendar",
        access_token="dead-token",
        refresh_token="dead-refresh",
    )
    db.add(integration)
    await db.flush()

    payload = BookingPayload(
        business_id=business_id,
        lead_id=lead_id,
        customer_id=None,
        service_id=service_id,
        provider_id=provider_id,
        start_time=datetime(2026, 5, 28, 17, 0, tzinfo=timezone.utc),
        end_time=datetime(2026, 5, 28, 18, 30, tzinfo=timezone.utc),
    )

    def _raise_refresh_error(*args, **kwargs):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    with patch("app.adapters.booking.google_calendar._build_service", side_effect=_raise_refresh_error):
        adapter = GoogleCalendarAdapter(db, business_id, integration)
        result = await adapter.create_booking(payload)

    # Just-failed booking stays tagged as google_calendar / error with a reason.
    assert result.external_system == "google_calendar"
    assert result.sync_status == "error"
    new_booking = await db.get(Booking, result.booking_id)
    assert new_booking is not None
    assert new_booking.sync_error_reason == TOKEN_REVOKED_REASON

    # Previously synced booking is left alone — the GCal event still exists.
    await db.refresh(prior_synced)
    assert prior_synced.external_system == "google_calendar"
    assert prior_synced.sync_status == "synced"
    assert prior_synced.external_booking_id == "gcal-event-prior"

    # Dead Integration row is dropped — Settings will show "Not connected"
    # and the factory will pick the native adapter from now on.
    remaining = await db.scalar(
        _select(Integration).where(Integration.business_id == business_id)
    )
    assert remaining is None


async def _seed_two_dentists_same_hours(db: AsyncSession) -> tuple[uuid.UUID, date]:
    """Seed a business whose two providers share identical hours on one day.

    Returns the business id and the day both providers work.
    """
    business_id = uuid.uuid4()
    target_day = date.today() + timedelta(days=7)
    db.add(
        Business(
            id=business_id,
            name="Sunrise Dental of Bellevue",
            timezone="America/Los_Angeles",
            vertical="dental",
            plan="standard",
        )
    )
    db.add(
        ServiceCatalogItem(
            business_id=business_id,
            name="Checkup & Cleaning",
            duration_min=60,
        )
    )
    for name in ("Dr. Edward Im", "Dr. Gina Gu"):
        provider_id = uuid.uuid4()
        db.add(Provider(id=provider_id, business_id=business_id, name=name, skills_json=[]))
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=target_day.weekday(),
                start_time=time(9, 0),
                end_time=time(12, 0),
            )
        )
    await db.flush()
    return business_id, target_day


@pytest.mark.parametrize(
    ("provider_name", "expected_provider", "hidden_provider"),
    [
        ("Dr. Gu", "Dr. Gina Gu", "Dr. Edward Im"),
        ("gina", "Dr. Gina Gu", "Dr. Edward Im"),
        ("Doctor Im", "Dr. Edward Im", "Dr. Gina Gu"),
    ],
    ids=["honorific-last-name", "lowercase-first-name", "spelled-out-doctor"],
)
async def test_get_availability_filters_to_requested_provider(
    db: AsyncSession, provider_name: str, expected_provider: str, hidden_provider: str
) -> None:
    # Regression: slots are deduped by time and the alphabetically-first provider
    # wins, so a customer asking for Dr. Gu only ever saw Dr. Im's slots.
    business_id, target_day = await _seed_two_dentists_same_hours(db)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Checkup",
                "date_preference": target_day.isoformat(),
                "provider_name": provider_name,
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    slot_lines = [line for line in result.splitlines() if line.strip()[:2] in ("1.", "2.")]
    assert slot_lines
    assert all(f"with {expected_provider}" in line for line in slot_lines)
    assert hidden_provider not in "\n".join(slot_lines)


async def test_get_availability_without_provider_name_keeps_one_provider_per_time(
    db: AsyncSession,
) -> None:
    business_id, target_day = await _seed_two_dentists_same_hours(db)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {"service_type": "Checkup", "date_preference": target_day.isoformat()}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    slot_lines = [line for line in result.splitlines() if line.strip()[:2] in ("1.", "2.")]
    assert len(slot_lines) == 2
    # Neither dentist has bookings, so the tie goes to the lower provider id
    # (not the alphabetically first name, which used to win every time).
    dentists = (
        await db.scalars(select(Provider).where(Provider.business_id == business_id))
    ).all()
    expected = min(dentists, key=lambda p: str(p.id)).name
    assert all(f"with {expected}" in line for line in slot_lines)


async def test_get_availability_offers_the_less_busy_provider_at_a_shared_time(
    db: AsyncSession,
) -> None:
    """Both dentists work 9am-noon. The one who would win the id tiebreak
    already has a 9-10am booking that day, so every time offered, including
    the 10am+ times both are free for, goes to the other dentist (least
    booked minutes wins, BACKLOG #21)."""
    business_id, target_day = await _seed_two_dentists_same_hours(db)
    dentists = sorted(
        (await db.scalars(select(Provider).where(Provider.business_id == business_id))).all(),
        key=lambda p: str(p.id),
    )
    busy, free = dentists  # `busy` has the lower id, so it would win a plain tiebreak
    service = await db.scalar(
        select(ServiceCatalogItem).where(ServiceCatalogItem.business_id == business_id)
    )
    pacific = pytz.timezone("America/Los_Angeles")
    db.add(
        Booking(
            business_id=business_id,
            service_id=service.id,
            provider_id=busy.id,
            start_time=pacific.localize(datetime.combine(target_day, time(9, 0))),
            end_time=pacific.localize(datetime.combine(target_day, time(10, 0))),
            status="scheduled",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {"service_type": "Checkup", "date_preference": target_day.isoformat()}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    offered = [line for line in result.splitlines() if "provider_id=" in line]
    assert offered, result
    assert all(f"with {free.name}" in line for line in offered), result


@pytest.mark.parametrize("input_order", ["a-first", "b-first"])
def test_dedupe_choice_does_not_depend_on_input_order(input_order: str) -> None:
    """Providers a and b both free at 9am and 10am, listed in either order.
    With 120 minutes already booked for a that day, both times go to b; with
    no bookings, both go to a (lower id). Times stay in order either way."""
    from types import SimpleNamespace

    from app.agents.tools.booking_tools import _dedupe_slots_by_time

    pacific = pytz.timezone("America/Los_Angeles")
    day = date(2026, 12, 7)
    a, b = "aaaaaaaa-0000-4000-8000-000000000000", "bbbbbbbb-0000-4000-8000-000000000000"

    def _slot(provider_id: str, hour: int) -> SimpleNamespace:
        start = pacific.localize(datetime.combine(day, time(hour, 0))).astimezone(pytz.UTC)
        return SimpleNamespace(provider_id=provider_id, start=start, end=start + timedelta(hours=1))

    pairs = [(a, b), (b, a)] if input_order == "a-first" else [(b, a), (a, b)]
    slots = [_slot(first, 9) for first in pairs[0]] + [_slot(first, 10) for first in pairs[1]]

    with_load = _dedupe_slots_by_time(slots, {(a, day): 120}, pacific)
    no_load = _dedupe_slots_by_time(slots, {}, pacific)

    assert [(s.provider_id, s.start.astimezone(pacific).hour) for s in with_load] == [(b, 9), (b, 10)]
    assert [(s.provider_id, s.start.astimezone(pacific).hour) for s in no_load] == [(a, 9), (a, 10)]


async def test_booked_minutes_count_active_bookings_by_local_day(db: AsyncSession) -> None:
    """A 60-minute and a 90-minute booking on the same Pacific day add up to
    150; a cancelled one is ignored; a 4:30pm Pacific booking (past midnight
    UTC) counts on its Pacific day, not the next UTC day."""
    from app.agents.tools.booking_tools import _booked_minutes_by_provider_day

    business_id, target_day = await _seed_two_dentists_same_hours(db)
    provider = (
        await db.scalars(select(Provider).where(Provider.business_id == business_id))
    ).first()
    service = await db.scalar(
        select(ServiceCatalogItem).where(ServiceCatalogItem.business_id == business_id)
    )
    pacific = pytz.timezone("America/Los_Angeles")

    def _at(hour: int, minute: int = 0) -> datetime:
        return pacific.localize(datetime.combine(target_day, time(hour, minute)))

    for start, minutes, status in [
        (_at(9), 60, "scheduled"),
        (_at(16, 30), 90, "rescheduled"),
        (_at(13), 60, "cancelled"),
    ]:
        db.add(
            Booking(
                business_id=business_id,
                service_id=service.id,
                provider_id=provider.id,
                start_time=start,
                end_time=start + timedelta(minutes=minutes),
                status=status,
            )
        )
    await db.flush()

    minutes = await _booked_minutes_by_provider_day(
        db, str(business_id), target_day, target_day, pacific
    )

    assert minutes == {(str(provider.id), target_day): 150}


@pytest.mark.parametrize(
    ("provider_name", "expected_phrases"),
    [
        ("Dr. Smith", ["No team member named 'Dr. Smith'", "Dr. Edward Im, Dr. Gina Gu"]),
        ("Dr.", ["More than one team member matches", "Dr. Edward Im, Dr. Gina Gu"]),
    ],
    ids=["unknown-name", "ambiguous-name"],
)
async def test_get_availability_unresolved_provider_asks_to_clarify(
    db: AsyncSession, provider_name: str, expected_phrases: list[str]
) -> None:
    business_id, target_day = await _seed_two_dentists_same_hours(db)

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Checkup",
                "date_preference": target_day.isoformat(),
                "provider_name": provider_name,
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    for phrase in expected_phrases:
        assert phrase in result
    assert "provider_id=" not in result


@pytest.mark.parametrize(
    ("refusal", "expected_text"),
    [
        ("duplicate-booking", "already has an active appointment"),
        ("malformed-provider-id", "provider_id must be copied"),
        ("malformed-lead-id-without-conversation", "lead_id must be the UUID"),
    ],
)
async def test_create_booking_refusals_write_a_tool_log(
    db: AsyncSession, refusal: str, expected_text: str
) -> None:
    """Regression (eval finding F9, lessons L9 rule 4): every early return of
    create_booking leaves a tool_logs row with the refusal as its error."""
    original_start = _future_local_utc(9, weekday=2)
    business_id, lead_id, provider_id, _booking_id = await _seed_lead_with_booking(
        db, original_start, original_start + timedelta(minutes=90)
    )
    args = {
        "lead_id": str(lead_id),
        "provider_id": str(provider_id),
        "service_type": "Furnace Repair",
        "start_time": _future_local_utc(14, weekday=1).isoformat(),
    }
    if refusal == "malformed-provider-id":
        args["provider_id"] = "Mike Patterson"
    elif refusal == "malformed-lead-id-without-conversation":
        args["lead_id"] = "Pat"

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    try:
        result = await create_booking.ainvoke(args)
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert expected_text in result
    logs = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "create_booking")))
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].error == result
    assert logs[0].input_json == args


async def _add_second_provider(
    db: AsyncSession, business_id: uuid.UUID, name: str = "Carlos Rivera"
) -> uuid.UUID:
    """Add a provider with the same Mon–Fri 8–5 hours as _seed_lead_with_booking's."""
    provider_id = uuid.uuid4()
    db.add(Provider(id=provider_id, business_id=business_id, name=name, skills_json=[]))
    for weekday in range(5):
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=weekday,
                start_time=time(8, 0),
                end_time=time(17, 0),
            )
        )
    await db.flush()
    return provider_id


@pytest.mark.parametrize("original_provider_free", [True, False], ids=["keeps", "hands-over"])
async def test_reschedule_hands_booking_to_the_provider_free_at_the_new_time(
    db: AsyncSession, original_provider_free: bool
) -> None:
    """Regression (eval finding F8): get_availability shows one provider per
    time, so the slot a customer picks may belong to another provider. The
    booking keeps its provider when they're free, and otherwise moves to one
    who is, instead of refusing a slot that was offered."""
    original_start = _future_local_utc(9, weekday=2)
    business_id, lead_id, mike_id, booking_id = await _seed_lead_with_booking(
        db, original_start, original_start + timedelta(minutes=90)
    )
    carlos_id = await _add_second_provider(db, business_id)
    new_start = _future_local_utc(14, weekday=1)
    if not original_provider_free:
        # Mike is busy at the new time with another customer's job.
        db.add(
            Booking(
                business_id=business_id,
                provider_id=mike_id,
                start_time=new_start,
                end_time=new_start + timedelta(minutes=90),
                status="scheduled",
            )
        )
        await db.flush()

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
    booking = await db.get(Booking, booking_id)
    assert booking.start_time.replace(tzinfo=UTC) == new_start
    if original_provider_free:
        assert booking.provider_id == mike_id
        # The customer was offered Carlos at this time, so the agent must be told it's Mike.
        assert "with Mike Patterson" in result
    else:
        assert booking.provider_id == carlos_id
        assert "with Carlos Rivera" in result


@pytest.mark.parametrize(
    ("service_name", "mike_is_free", "expected"),
    [
        pytest.param("Furnace Repair", True, "Mike Patterson", id="own-technician-is-free"),
        pytest.param("Furnace Repair", False, "Carlos Rivera", id="own-technician-is-busy"),
        pytest.param("Duct Cleaning", True, "Carlos Rivera", id="a-different-service"),
    ],
)
async def test_moving_an_appointment_offers_its_own_technician(
    db: AsyncSession, service_name: str, mike_is_free: bool, expected: str
) -> None:
    """Mike has the customer's furnace repair; Carlos has less work that day, so he'd
    normally be offered. When moving the repair, Mike is offered if he's free, because
    the move keeps him. Asking about another service follows the usual least-busy rule."""
    original_start = _future_local_utc(9, weekday=2)
    business_id, lead_id, mike_id, _booking_id = await _seed_lead_with_booking(
        db, original_start, original_start + timedelta(minutes=90)
    )
    await _add_second_provider(db, business_id)
    db.add(ServiceCatalogItem(business_id=business_id, name="Duct Cleaning", duration_min=90))
    conversation = Conversation(
        business_id=business_id, lead_id=lead_id, channel="chat", status="open"
    )
    db.add(conversation)
    # Mike's other job on the new day: two hours at its end, or the whole day.
    new_day = _future_local_utc(8, weekday=1)
    busy_from = new_day + timedelta(hours=7) if mike_is_free else new_day
    db.add(
        Booking(
            business_id=business_id,
            provider_id=mike_id,
            start_time=busy_from,
            end_time=new_day + timedelta(hours=9),
            status="scheduled",
        )
    )
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation.id))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": service_name,
                "date_preference": f"{new_day:%Y-%m-%d} morning",
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    offered = [line for line in result.splitlines() if "provider_id=" in line]
    assert offered, result
    assert all(f"with {expected}" in line for line in offered), result


async def test_google_calendar_reschedule_retitles_event_on_provider_handover(
    db: AsyncSession,
) -> None:
    """The GCal event title names the provider, so a handover patches it too."""
    from unittest.mock import MagicMock, patch

    from app.adapters.booking.base import ReschedulePayload
    from app.adapters.booking.google_calendar import GoogleCalendarAdapter

    original_start = _future_local_utc(9, weekday=2)
    business_id, _lead_id, _mike_id, booking_id = await _seed_lead_with_booking(
        db, original_start, original_start + timedelta(minutes=90)
    )
    carlos_id = await _add_second_provider(db, business_id)
    booking = await db.get(Booking, booking_id)
    booking.external_system = "google_calendar"
    booking.external_booking_id = "gcal-event-abc"
    integration = Integration(
        business_id=business_id,
        provider="google_calendar",
        access_token="fake-token",
        refresh_token="fake-refresh",
    )
    db.add(integration)
    await db.flush()
    new_start = _future_local_utc(14, weekday=1)

    mock_service = MagicMock()
    patch_call = mock_service.events.return_value.patch
    with patch("app.adapters.booking.google_calendar._build_service", return_value=mock_service):
        adapter = GoogleCalendarAdapter(db, business_id, integration)
        await adapter.reschedule_booking(
            booking_id,
            ReschedulePayload(
                start_time=new_start,
                end_time=new_start + timedelta(minutes=90),
                provider_id=carlos_id,
            ),
        )

    body = patch_call.call_args.kwargs["body"]
    assert "Carlos Rivera" in body["summary"]
    assert body["start"]["dateTime"] == new_start.isoformat()


@pytest.mark.parametrize("date_preference", ["later this week", "a later day this week"])
async def test_get_availability_later_day_starts_after_the_existing_booking(
    db: AsyncSession, date_preference: str
) -> None:
    """Regression (calendar_reschedule eval): a customer moving an appointment
    to "later this week" was offered the appointment's own day. With an active
    booking, a later-day request starts the day after it."""
    import pytz

    local_tz = pytz.timezone("America/Los_Angeles")
    booking_day = date.today() + timedelta(days=1)
    booking_start = local_tz.localize(datetime.combine(booking_day, time(10, 0))).astimezone(
        UTC
    )
    business_id, lead_id, provider_id, _booking_id = await _seed_lead_with_booking(
        db, booking_start, booking_start + timedelta(minutes=90)
    )
    for weekday in (5, 6):  # the fixture covers Mon–Fri; open weekends too
        db.add(
            ProviderAvailability(
                provider_id=provider_id, weekday=weekday, start_time=time(8, 0), end_time=time(17, 0)
            )
        )
    conversation = Conversation(
        business_id=business_id, lead_id=lead_id, channel="chat", status="open"
    )
    db.add(conversation)
    await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation.id))
    try:
        result = await get_availability.ainvoke(
            {"service_type": "Furnace Repair", "date_preference": date_preference}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    # Slots are listed earliest first, so the old range (starting today) always
    # led with today or, late in the day, the booking day itself.
    for too_early in (date.today(), booking_day):
        assert too_early.strftime("%A %B %-d") not in result, result
    day_after = booking_day + timedelta(days=1)
    assert day_after.strftime("%A %B %-d") in result, result
