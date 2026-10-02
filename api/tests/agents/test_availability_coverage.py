"""get_availability must describe how much of the day its short list represents.

The tool shows at most two or three options, but it used to label that list "only
the slots listed below are currently bookable" — so when a customer asked for the
afternoon of a wide-open day, the agent answered that the day was full. These tests
pin the truthful-coverage contract: an accurate count, a spread of options, and no
exclusivity claim.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta

import pytest
import pytz
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools import get_availability
from app.agents.tools.booking_tools import _spread_slots
from app.models import Business, Conversation, Provider, ProviderAvailability, ServiceCatalogItem

pytestmark = pytest.mark.asyncio


async def _seed_open_day(
    db: AsyncSession,
    *,
    open_at: time = time(8, 0),
    close_at: time = time(18, 0),
    weekdays: tuple[int, ...] | None = None,
) -> tuple[date, uuid.UUID, uuid.UUID]:
    """Seed a business whose only provider is free all day on the target weekday.

    Args:
        open_at: Start of the provider's daily availability window (local time).
        close_at: End of that window.
        weekdays: Weekdays to open, defaulting to just the target day's weekday.

    Returns:
        (target_day, business_id, conversation_id)
    """
    target_day = date.today() + timedelta(days=7)
    business_id, provider_id, conversation_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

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
            id=uuid.uuid4(), business_id=business_id, name="AC Repair", duration_min=90
        )
    )
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    for weekday in weekdays if weekdays is not None else (target_day.weekday(),):
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=weekday,
                start_time=open_at,
                end_time=close_at,
            )
        )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
            state_json={},
        )
    )
    await db.flush()
    return target_day, business_id, conversation_id


async def _ask(
    business_id: uuid.UUID, conversation_id: uuid.UUID, db: AsyncSession, preference: str
) -> str:
    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business_id))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        return await get_availability.ainvoke(
            {"service_type": "AC Repair", "date_preference": preference}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)


async def test_wide_open_day_reports_the_full_count(db: AsyncSession) -> None:
    """8am-6pm with nothing booked is 18 openings, and the response says so."""
    target_day, business_id, conversation_id = await _seed_open_day(db)

    result = await _ask(business_id, conversation_id, db, target_day.isoformat())

    assert "Showing 2 of 18 open times" in result
    assert "(8:00 AM to 4:30 PM)" in result
    assert "Do not describe the day as full" in result
    # The old exclusivity claim is what licensed "that's all we have".
    assert "Only the slots listed below are currently bookable" not in result


async def test_afternoon_request_is_not_capped_to_the_morning(db: AsyncSession) -> None:
    """The regression: an afternoon ask on a wide-open day returns afternoon times."""
    target_day, business_id, conversation_id = await _seed_open_day(db)

    result = await _ask(
        business_id, conversation_id, db, f"{target_day.strftime('%A %B %-d')} afternoon"
    )

    slot_lines = [line for line in result.splitlines() if line.strip().startswith(("1.", "2."))]
    assert len(slot_lines) == 2
    assert all("PM" in line for line in slot_lines), slot_lines
    assert "8:00 AM" not in result
    assert "Showing 2 of 10 open times" in result


async def test_options_are_spread_across_the_day(db: AsyncSession) -> None:
    """Two adjacent 30-minute starts imply a full day; the second option must jump."""
    target_day, business_id, conversation_id = await _seed_open_day(db)

    result = await _ask(business_id, conversation_id, db, target_day.isoformat())

    assert "8:00 AM to 9:30 AM" in result
    assert "8:30 AM to 10:00 AM" not in result
    assert "12:30 PM to 2:00 PM" in result


async def test_next_available_day_keeps_both_options_on_that_day(db: AsyncSession) -> None:
    """Spreading must not scatter the two options across different days.

    A customer who asks for today and has to be pushed out wants two choices on the
    soonest day, not one Monday and one Thursday.
    """
    target_day, business_id, conversation_id = await _seed_open_day(db, weekdays=tuple(range(7)))

    result = await _ask(business_id, conversation_id, db, "today")

    slot_lines = [line for line in result.splitlines() if line.strip().startswith(("1.", "2."))]
    assert len(slot_lines) == 2
    days = {line.split(",")[0].split(". ", 1)[1] for line in slot_lines}
    assert len(days) == 1, f"options landed on different days: {days}"


async def test_narrow_requests_keep_their_ordering_and_skip_the_count(db: AsyncSession) -> None:
    """ "Latest" must still answer with the latest slots — no spread, no coverage note."""
    target_day, business_id, conversation_id = await _seed_open_day(db)

    result = await _ask(
        business_id, conversation_id, db, f"latest on {target_day.strftime('%A %B %-d')}"
    )

    assert "4:30 PM to 6:00 PM" in result
    assert "open times on" not in result


async def test_this_week_scan_reports_a_true_count_not_a_hedge(db: AsyncSession) -> None:
    """Regression for BACKLOG.md #14: the default "this week" multi-day scan used
    to be capped at MAX_AVAILABILITY_SLOTS (6), so it could only ever see the
    first few hours of the first open day and fell back to a vague "more times
    may be open" hedge instead of a real count. Open every weekday except
    today so "this week" (today..today+5) always lands on a full open day,
    whatever day or time the suite runs, and assert the uncapped scan reports
    the true total.

    Today stays closed because the scan starts at the first open day. Late in
    the afternoon, today's remaining slots all fit in the short list, and the
    tool rightly reports "That is every open time", with no count to assert
    (failed on a Friday at 3:40 PM Pacific, 2026-10-02).
    """
    business_today = datetime.now(pytz.timezone("America/Los_Angeles")).date()
    business_id, provider_id, conversation_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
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
            id=uuid.uuid4(), business_id=business_id, name="AC Repair", duration_min=90
        )
    )
    db.add(Provider(id=provider_id, business_id=business_id, name="Mike Patterson", skills_json=[]))
    for weekday in range(7):
        if weekday == business_today.weekday():
            continue
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=weekday,
                start_time=time(8, 0),
                end_time=time(18, 0),
            )
        )
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            channel="chat",
            status="open",
            state_json={},
        )
    )
    await db.flush()

    result = await _ask(business_id, conversation_id, db, "this week")

    assert "More times may be open" not in result
    assert "Showing" in result and "open times on" in result


async def test_fully_booked_day_is_not_described_as_partial(db: AsyncSession) -> None:
    """A short window with only two openings says so instead of implying more exist."""
    # 8-10am fits exactly two 90-minute appointments: 8:00 and 8:30.
    target_day, business_id, conversation_id = await _seed_open_day(
        db, open_at=time(8, 0), close_at=time(10, 0)
    )

    result = await _ask(business_id, conversation_id, db, target_day.isoformat())

    assert "That is every open time on" in result
    assert "Showing 2 of" not in result


@pytest.mark.parametrize(
    ("count", "limit", "expected_indexes"),
    [
        (1, 2, [0]),  # fewer slots than asked for
        (2, 2, [0, 1]),  # exactly the limit — nothing to spread
        (18, 2, [0, 9]),  # a full day: earliest plus midday
        (12, 3, [0, 4, 8]),  # near-time limit spreads into thirds
    ],
)
async def test_spread_slots_picks_even_fractions(count, limit, expected_indexes) -> None:
    """_spread_slots always leads with the earliest and samples the rest evenly."""
    local_tz = pytz.timezone("America/Los_Angeles")

    class FakeSlot:
        """Minimal stand-in exposing only the .start that _spread_slots reads."""

        def __init__(self, index: int) -> None:
            self.index = index
            # All on one day, so the same-day preference is a no-op here.
            self.start = local_tz.localize(
                datetime(2026, 8, 3, 8, 0) + timedelta(minutes=30 * index)
            )

    slots = [FakeSlot(i) for i in range(count)]
    assert [slot.index for slot in _spread_slots(slots, limit, local_tz)] == expected_indexes
