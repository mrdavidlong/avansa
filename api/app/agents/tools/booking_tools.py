"""Availability and booking tools for the agent runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog
from langchain_core.tools import tool
from sqlalchemy import select

from app.agents.context import (
    current_business_id,
    current_conversation_id,
    db_session,
    serialize_session,
)
from app.agents.tools.tool_logger import write_tool_log
from app.models import (
    Booking,
    Business,
    Conversation,
    Customer,
    Lead,
    Provider,
    ServiceCatalogItem,
    provider_can_perform,
)
from app.services.owner_notifications import notify_owner
from app.services.lead_outcomes import set_lead_stage

if TYPE_CHECKING:
    from datetime import date
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

log = structlog.get_logger()


def _dedupe_slots_by_time(slots, booked_minutes=None, local_tz=None, current_provider_id=None):
    """Keep one provider per customer-visible time window, chosen on purpose.

    The customer sees times, not technicians, so when several providers are
    free at the same time only one is offered. Which one used to be whoever
    came first in the list: alphabetically first on the normal path, database
    row order on the "around a time" path, so one technician was booked solid
    before another got anything (BACKLOG #21). Now the provider with the
    fewest booked minutes that day wins, and provider id breaks any remaining
    tie, so the same request always gets the same answer.

    Args:
        slots: Candidate slots in the order they should be shown; that order
            of times is kept.
        booked_minutes: Minutes already booked per (provider id, local date),
            from `_booked_minutes_by_provider_day`. None or missing entries
            count as 0, leaving provider id as the only tiebreak.
        local_tz: The business timezone, to tell which day a slot is on.
        current_provider_id: When the customer is moving an appointment, the
            technician who already has it. They win whenever they're free, because
            reschedule_booking keeps them; offering someone else meant telling the
            customer one name and booking another (2026-12-13).

    Returns:
        One slot per (start, end), in first-seen order.
    """
    booked_minutes = booked_minutes or {}

    def _rank(slot) -> tuple[bool, int, str]:
        day = slot.start.astimezone(local_tz).date() if local_tz else slot.start.date()
        provider_id = str(slot.provider_id)
        return (
            provider_id != current_provider_id,
            booked_minutes.get((provider_id, day), 0),
            provider_id,
        )

    chosen: dict[tuple, object] = {}
    for slot in slots:
        key = (slot.start, slot.end)
        if key not in chosen or _rank(slot) < _rank(chosen[key]):
            chosen[key] = slot
    return list(chosen.values())


async def _booked_minutes_by_provider_day(
    db, business_id: str, date_start, date_end, local_tz
) -> dict[tuple[str, object], int]:
    """Minutes each provider already has booked on each local day in the range.

    Keyed by (provider id as a string, local date); used to offer the least
    busy technician when several are free at the same time. Counts active
    bookings only (scheduled or rescheduled), by their start day in the
    business's timezone.
    """
    from datetime import datetime
    from uuid import UUID as _UUID

    import pytz

    range_start = local_tz.localize(datetime.combine(date_start, datetime.min.time()))
    range_end = local_tz.localize(datetime.combine(date_end, datetime.max.time()))
    rows = await db.execute(
        select(Booking.provider_id, Booking.start_time, Booking.end_time).where(
            Booking.business_id == _UUID(str(business_id)),
            Booking.provider_id.is_not(None),
            Booking.status.in_(["scheduled", "rescheduled"]),
            Booking.start_time >= range_start.astimezone(pytz.UTC),
            Booking.start_time <= range_end.astimezone(pytz.UTC),
        )
    )
    minutes: dict[tuple[str, object], int] = {}
    for provider_id, start, end in rows:
        start = start if start.tzinfo else start.replace(tzinfo=pytz.UTC)
        end = end if end.tzinfo else end.replace(tzinfo=pytz.UTC)
        key = (str(provider_id), start.astimezone(local_tz).date())
        minutes[key] = minutes.get(key, 0) + int((end - start).total_seconds() // 60)
    return minutes


def _slot_start_minutes(slot, local_tz) -> int:
    local_start = slot.start.astimezone(local_tz)
    return local_start.hour * 60 + local_start.minute


def _balanced_near_slots(slots, anchor_time, local_tz, *, limit: int = 3):
    """Return exact anchor, nearest before, and nearest after when available."""
    anchor_minutes = anchor_time.hour * 60 + anchor_time.minute

    def distance(slot) -> int:
        return abs(_slot_start_minutes(slot, local_tz) - anchor_minutes)

    exact = sorted(
        [slot for slot in slots if _slot_start_minutes(slot, local_tz) == anchor_minutes],
        key=lambda slot: (slot.start, slot.provider_name),
    )
    before = sorted(
        [slot for slot in slots if _slot_start_minutes(slot, local_tz) < anchor_minutes],
        key=lambda slot: (distance(slot), slot.start, slot.provider_name),
    )
    after = sorted(
        [slot for slot in slots if _slot_start_minutes(slot, local_tz) > anchor_minutes],
        key=lambda slot: (distance(slot), slot.start, slot.provider_name),
    )

    selected = []
    for bucket in (exact, before, after):
        if bucket and len(selected) < limit:
            selected.append(bucket[0])

    selected_keys = {(slot.start, slot.end) for slot in selected}
    if len(selected) < limit:
        for slot in sorted(
            slots, key=lambda slot: (distance(slot), slot.start, slot.provider_name)
        ):
            key = (slot.start, slot.end)
            if key in selected_keys:
                continue
            selected.append(slot)
            selected_keys.add(key)
            if len(selected) >= limit:
                break

    return selected


def _local_day_label(slot, local_tz) -> str:
    """Human day label for a slot in business-local time, e.g. "Monday July 27"."""
    return slot.start.astimezone(local_tz).strftime("%A %B %-d")


def _spread_slots(slots, limit: int, local_tz):
    """Pick `limit` options spread across the day rather than the first `limit` in a row.

    Consecutive 30-minute starts ("8:00 or 8:30?") read as if the day is nearly full,
    and the two options waste the customer's second choice. The earliest slot always
    leads — most customers want the soonest — and the remaining picks are sampled at
    even fractions of the list, so a wide-open day is offered as e.g. 8:00 AM or
    12:30 PM. Mirrors the "spread across the window" rule in the system prompt.

    Spreading stays inside the soonest day when that day has enough openings: someone
    asking for the next available appointment wants two choices on the first day we
    can come out, not one on Monday and one on Thursday.

    Args:
        slots: Bookable slots for the request, ordered by start time.
        limit: How many to surface (2 normally, 3 for around/close-to requests).
        local_tz: Business timezone, used to group slots by calendar day.

    Returns:
        At most `limit` slots, still ordered by start time.
    """
    if len(slots) <= limit:
        return list(slots)

    first_day = _local_day_label(slots[0], local_tz)
    same_day = [slot for slot in slots if _local_day_label(slot, local_tz) == first_day]
    pool = same_day if len(same_day) >= limit else slots

    indexes = [0] + [round(len(pool) * step / limit) for step in range(1, limit)]
    return [pool[index] for index in sorted(set(indexes))]


def _coverage_note(offered_slots, visible_slots, local_tz, *, complete: bool) -> str | None:
    """Tell the model how much of the day the listed slots actually represent.

    Without this the model treats the two options it was handed as the entire day and
    tells customers a day is full when it isn't. Only emitted when every shown slot
    falls on one local day, so the count and time range are unambiguous.

    Args:
        offered_slots: Every bookable slot the lookup found for the request.
        visible_slots: The subset being shown to the customer.
        local_tz: Business timezone, for day/time labels.
        complete: Whether the lookup was uncapped, i.e. offered_slots really is every
            open time matching the request (see lookup_limit).

    Returns:
        A sentence for the tool response, or None when the shown slots span days.
    """
    if not visible_slots:
        return None

    day_labels = {_local_day_label(slot, local_tz) for slot in visible_slots}
    if len(day_labels) != 1:
        return None
    day_label = day_labels.pop()

    if not complete:
        return (
            f"More times may be open on {day_label} beyond those listed — call "
            "get_availability again with that day plus a time of day to see them."
        )

    same_day = [slot for slot in offered_slots if _local_day_label(slot, local_tz) == day_label]
    if len(same_day) <= len(visible_slots):
        return f"That is every open time on {day_label}."

    first = same_day[0].start.astimezone(local_tz).strftime("%-I:%M %p")
    last = same_day[-1].start.astimezone(local_tz).strftime("%-I:%M %p")
    return (
        f"Showing {len(visible_slots)} of {len(same_day)} open times on {day_label} "
        f"({first} to {last}). Do not describe the day as full or as having only these "
        "times. If the customer wants a different part of the day, call get_availability "
        f'again with that day plus the time of day (e.g. "{day_label} morning", '
        f'"{day_label} afternoon").'
    )


def _time_preference_bounds(preference: str) -> tuple[int | None, int | None]:
    """Return local-hour bounds for broad time-of-day phrases."""
    preference_lower = preference.lower()
    if "morning" in preference_lower:
        return None, 12
    if "afternoon" in preference_lower:
        return 12, 17
    if "evening" in preference_lower:
        return 17, None
    return None, None


def _exact_time_preference(preference: str):
    """Return an exact local start time from phrases like "4pm" or "4:30 PM"."""
    import re
    from datetime import time

    match = re.search(
        r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b",
        preference.lower(),
    )
    if not match:
        return None

    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    meridiem = match.group(3)
    if meridiem == "am" and hour == 12:
        hour = 0
    elif meridiem == "pm" and hour != 12:
        hour += 12
    return time(hour, minute)


def _is_today_preference(preference: str) -> bool:
    preference_lower = preference.lower()
    return any(
        phrase in preference_lower
        for phrase in (
            "today",
            "to day",
            "good day",
            "same day",
            "this day",
            "right now",
            "as soon as possible",
            "asap",
        )
    )


def _is_more_times_intent(preference: str) -> bool:
    """Detect whether the customer is asking for slots AFTER the ones already offered.

    The cursor in _last_offered_after_start_time skips past previously-offered
    slots. That's right for "any later options?" but wrong for a same-day
    re-call where the customer is picking a slot they already saw — the cursor
    would hide the slot they want. Only fire the cursor on explicit
    later/more/after intent.
    """
    preference_lower = preference.lower()
    more_phrases = (
        "later",
        "after that",
        "after this",
        "afterwards",
        "more option",
        "more options",
        "more slot",
        "more slots",
        "more time",
        "more times",
        "another time",
        "another option",
        "another slot",
        "different time",
        "different option",
        "different slot",
        "any other",
        "anything else",
        "what else",
        "else available",
        "next available",
        "show more",
        "show me more",
        "any more",
    )
    return any(phrase in preference_lower for phrase in more_phrases)


def _is_latest_time_intent(preference: str) -> bool:
    preference_lower = preference.lower()
    latest_phrases = (
        "latest",
        "last available",
        "last slot",
        "end of day",
        "end-of-day",
        "late as possible",
        "as late as possible",
    )
    return any(phrase in preference_lower for phrase in latest_phrases)


def _is_earliest_time_intent(preference: str) -> bool:
    preference_lower = preference.lower()
    earliest_phrases = (
        "earliest",
        "first available",
        "first slot",
        "start of day",
        "start-of-day",
        "early as possible",
        "as early as possible",
    )
    return any(phrase in preference_lower for phrase in earliest_phrases)


def _later_day_range(preference: str, today: date | None = None) -> tuple[date, date] | None:
    """Date range for "after <day>" / "later than <day>" phrases, else None.

    "Later than Thursday October 1" means the days AFTER Thursday, not
    Thursday itself: returns the week starting the day after the anchor's
    last day. Phrases anchored on a clock time ("after 3pm") are not day
    ranges and return None, as do anchors that don't parse as a date.
    """
    import re
    from datetime import timedelta

    match = re.search(r"\b(?:after|later than|past)\s+(.+)$", preference.lower())
    if match is None or _exact_time_preference(match.group(1)) is not None:
        return None
    anchor = _parse_date_preference(match.group(1), today=today)
    if anchor is None:
        return None
    first_day = anchor[1] + timedelta(days=1)
    return first_day, first_day + timedelta(days=6)


def _wants_a_later_day(preference: str) -> bool:
    """Whether a preference asks for a later DAY ("later this week", "a later
    date"), as opposed to a later time ("a little later", "later than 3pm")."""
    import re

    lower = preference.lower()
    return (
        re.search(r"\blater\b", lower) is not None
        and re.search(r"\b(day|days|date|week)\b", lower) is not None
        and _exact_time_preference(preference) is None
    )


def _relative_time_direction(preference: str) -> str | None:
    """Return before/after/near for phrases relative to a clock time.

    Matches whole words, not substrings: "afternoon" must not read as the
    relative phrase "after". A false direction here isn't cosmetic — a truthy
    direction makes get_availability inherit the *previous* turn's anchor clock
    time (the previous_intent branch below), which then filters out slots the
    customer actually asked for. "nearby" is listed separately because a
    word-boundary match on "near" won't find it.
    """
    import re

    # "after Thursday" / "later this week" ask for later days (see
    # _later_day_range, _wants_a_later_day), not a position relative to a
    # clock time.
    if _later_day_range(preference) is not None or _wants_a_later_day(preference):
        return None
    preference_lower = preference.lower()
    for direction, phrases in (
        ("before", ("earlier", "before")),
        ("after", ("later", "after")),
        ("near", ("around", "close to", "near", "nearby")),
    ):
        if any(re.search(rf"\b{phrase}\b", preference_lower) for phrase in phrases):
            return direction
    return None


async def _save_last_availability_intent(
    *,
    conversation_id: str | None,
    service_name: str,
    date_preference: str,
    date_start=None,
    date_end=None,
    wants_latest_time: bool = False,
    wants_earliest_time: bool = False,
    local_start_time=None,
    local_start_hour: int | None = None,
    local_end_hour: int | None = None,
    relative_direction: str | None = None,
) -> None:
    if not conversation_id:
        return

    from uuid import UUID

    try:
        conv_uuid = UUID(conversation_id)
    except ValueError:
        return

    db = db_session.get()
    conversation = await db.get(Conversation, conv_uuid)
    if conversation is None:
        return

    state = dict(conversation.state_json or {})
    state["last_availability_intent"] = {
        "service_name": service_name,
        "date_preference": date_preference,
        "date_start": date_start.isoformat() if date_start else None,
        "date_end": date_end.isoformat() if date_end else None,
        "wants_latest_time": wants_latest_time,
        "wants_earliest_time": wants_earliest_time,
        "local_start_time": local_start_time.isoformat() if local_start_time else None,
        "local_start_hour": local_start_hour,
        "local_end_hour": local_end_hour,
        "relative_direction": relative_direction,
    }
    conversation.state_json = state
    await db.flush()


async def _save_last_offered_slots(
    *,
    conversation_id: str | None,
    service_name: str,
    date_preference: str,
    slots,
    local_tz,
    wants_latest_time: bool = False,
    wants_earliest_time: bool = False,
    local_start_time=None,
    local_start_hour: int | None = None,
    local_end_hour: int | None = None,
    relative_direction: str | None = None,
) -> None:
    """Store raw slot metadata on the conversation for the next turn."""
    if not conversation_id:
        return

    from uuid import UUID

    try:
        conv_uuid = UUID(conversation_id)
    except ValueError:
        return

    db = db_session.get()
    conversation = await db.get(Conversation, conv_uuid)
    if conversation is None:
        return

    state = dict(conversation.state_json or {})
    state["last_offered_slots"] = [
        {
            "label": slot.label(),
            "service_name": service_name,
            "date_preference": date_preference,
            "provider": slot.provider_name,
            "provider_id": slot.provider_id,
            "start_time": slot.start.isoformat(),
            "end_time": slot.end.isoformat(),
            "local_date": slot.start.astimezone(local_tz).date().isoformat(),
            "local_start_time": slot.start.astimezone(local_tz).strftime("%-I:%M %p"),
            "local_end_time": slot.end.astimezone(local_tz).strftime("%-I:%M %p"),
        }
        for slot in slots
    ]
    state["last_availability_intent"] = {
        "service_name": service_name,
        "date_preference": date_preference,
        "date_start": slots[0].start.astimezone(local_tz).date().isoformat() if slots else None,
        "date_end": slots[-1].start.astimezone(local_tz).date().isoformat() if slots else None,
        "wants_latest_time": wants_latest_time,
        "wants_earliest_time": wants_earliest_time,
        "local_start_time": local_start_time.isoformat() if local_start_time else None,
        "local_start_hour": local_start_hour,
        "local_end_hour": local_end_hour,
        "relative_direction": relative_direction,
    }
    # Flush immediately rather than leaving the write pending until the end of the
    # request. The next turn's system prompt AND the availability-refinement safety
    # net in graph.py both key off last_offered_slots, so losing it silently makes
    # the agent answer scheduling questions from a stale, partial list. A pending
    # write used to be dropped whenever another tool in the same turn flushed
    # concurrently; @serialize_session now prevents that overlap, and flushing here
    # means any remaining failure surfaces as an error instead of a missing key.
    conversation.state_json = state
    await db.flush()


async def _last_availability_intent(
    *,
    conversation_id: str | None,
    service_name: str,
):
    if not conversation_id:
        return {}

    from uuid import UUID

    try:
        conv_uuid = UUID(conversation_id)
    except ValueError:
        return {}

    db = db_session.get()
    conversation = await db.get(Conversation, conv_uuid)
    if conversation is None:
        return {}

    intent = (conversation.state_json or {}).get("last_availability_intent") or {}
    if intent.get("service_name") != service_name:
        return {}
    return intent


async def _last_offered_after_start_time(
    *,
    conversation_id: str | None,
    service_name: str,
    date_start,
    date_end,
    local_tz,
):
    """Return the latest previously offered slot start within this service/date range."""
    if not conversation_id:
        return None

    from datetime import datetime
    from uuid import UUID

    try:
        conv_uuid = UUID(conversation_id)
    except ValueError:
        return None

    db = db_session.get()
    conversation = await db.get(Conversation, conv_uuid)
    if conversation is None:
        return None

    latest = None
    for slot in (conversation.state_json or {}).get("last_offered_slots") or []:
        if slot.get("service_name") != service_name:
            continue
        try:
            start = datetime.fromisoformat(slot["start_time"])
        except (KeyError, TypeError, ValueError):
            continue
        local_date = start.astimezone(local_tz).date()
        if date_start <= local_date <= date_end and (latest is None or start > latest):
            latest = start
    return latest


async def _last_offered_date_range(
    *,
    conversation_id: str | None,
    service_name: str,
):
    """Resolve "that day" style follow-ups to the last offered slot date."""
    if not conversation_id:
        return None

    from datetime import date
    from uuid import UUID

    try:
        conv_uuid = UUID(conversation_id)
    except ValueError:
        return None

    db = db_session.get()
    conversation = await db.get(Conversation, conv_uuid)
    if conversation is None:
        return None

    dates = []
    for slot in (conversation.state_json or {}).get("last_offered_slots") or []:
        if slot.get("service_name") != service_name:
            continue
        try:
            dates.append(date.fromisoformat(slot["local_date"]))
        except (KeyError, TypeError, ValueError):
            continue
    if not dates:
        intent = (conversation.state_json or {}).get("last_availability_intent") or {}
        if intent.get("service_name") == service_name and intent.get("date_start"):
            try:
                start = date.fromisoformat(intent["date_start"])
                end = date.fromisoformat(intent.get("date_end") or intent["date_start"])
                return start, end
            except (TypeError, ValueError):
                return None
        return None

    last_date = max(dates)
    return last_date, last_date


def _parse_date_preference(preference: str, today: date | None = None) -> tuple[date, date] | None:
    """Convert a human date preference string to a (start, end) date range.

    Handles: "tomorrow", "today", "this week", "next week", "weekend",
    "May 30th", "May 30", "30th of May", YYYY-MM-DD, day names ("Thursday").
    Returns None when parsing fails so the caller can ask for clarification
    instead of silently offering the wrong date range.
    """
    from datetime import date, timedelta
    import re

    today = today or date.today()
    preference_lower = preference.lower().strip()

    # Must come first: "later than Thursday" contains "Thursday", which the
    # day-name branch below would otherwise return as the range itself, so a
    # reschedule to "a later day" was offered the same day again.
    later_days = _later_day_range(preference, today=today)
    if later_days is not None:
        return later_days

    today_phrases = {
        "today",
        "to day",
        "good day",
        "same day",
        "this day",
        "right now",
        "as soon as possible",
        "asap",
    }
    if any(phrase in preference_lower for phrase in today_phrases):
        return today, today
    if "tomorrow" in preference_lower:
        d = today + timedelta(days=1)
        return d, d
    if "weekend" in preference_lower:
        days_to_sat = (5 - today.weekday()) % 7 or 7
        sat = today + timedelta(days=days_to_sat)
        return sat, sat + timedelta(days=1)
    if "this week" in preference_lower:
        return today, today + timedelta(days=5)
    if "next week" in preference_lower:
        start = today + timedelta(days=7 - today.weekday())
        return start, start + timedelta(days=4)

    # Try YYYY-MM-DD.
    m = re.search(r"\d{4}-\d{2}-\d{2}", preference)
    if m:
        try:
            d = date.fromisoformat(m.group())
            return d, d
        except ValueError:
            pass

    # Try "Month Day" / "Day Month" patterns: "May 30th", "May 30", "30 May", "30th of May".
    _month_map = {
        "january": 1,
        "jan": 1,
        "february": 2,
        "feb": 2,
        "march": 3,
        "mar": 3,
        "april": 4,
        "apr": 4,
        "may": 5,
        "june": 6,
        "jun": 6,
        "july": 7,
        "jul": 7,
        "august": 8,
        "aug": 8,
        "september": 9,
        "sep": 9,
        "sept": 9,
        "october": 10,
        "oct": 10,
        "november": 11,
        "nov": 11,
        "december": 12,
        "dec": 12,
    }
    _mp = "|".join(
        sorted(_month_map, key=len, reverse=True)
    )  # longest-first avoids partial matches
    _ord = r"(?:st|nd|rd|th)?"
    parsed_month: int | None = None
    parsed_day: int | None = None
    # "May 30th" / "May 30"
    m2 = re.search(rf"\b({_mp})\s+(\d{{1,2}}){_ord}\b", preference_lower)
    if m2:
        parsed_month = _month_map[m2.group(1)]
        parsed_day = int(m2.group(2))
    else:
        # "30th of May" / "30 May"
        m2 = re.search(rf"\b(\d{{1,2}}){_ord}(?:\s+of)?\s+({_mp})\b", preference_lower)
        if m2:
            parsed_day = int(m2.group(1))
            parsed_month = _month_map[m2.group(2)]
    if parsed_month and parsed_day:
        try:
            d = date(today.year, parsed_month, parsed_day)
            if d < today:
                d = date(today.year + 1, parsed_month, parsed_day)
            return d, d
        except ValueError:
            pass

    # Handle day names: "Thursday", "this Thursday", "next Friday", etc.
    _day_names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    for idx, day_name in enumerate(_day_names):
        if day_name in preference_lower:
            days_ahead = (idx - today.weekday()) % 7
            if days_ahead == 0:
                days_ahead += 7
            d = today + timedelta(days=days_ahead)
            return d, d

    # Ask for clarification rather than silently offering the wrong date range.
    log.warning("date_preference.parse_failed", preference=preference)
    return None


async def _resolve_requested_provider(
    db: AsyncSession, business_id: UUID, provider_name: str
) -> Provider | str:
    """Match a customer-requested team member to one of the business's providers.

    Matching is a case-insensitive substring match on the provider's name, with
    honorifics stripped from the request so "Dr. Gu" matches "Dr. Gina Gu".

    Args:
        db: Session scoped to the current request.
        business_id: The tenant whose providers are searched.
        provider_name: The name as the customer said it.

    Returns:
        The single matching Provider, or a message for the agent to relay when
        no provider or more than one provider matches.
    """
    import re

    result = await db.execute(
        select(Provider).where(Provider.business_id == business_id).order_by(Provider.name)
    )
    providers = list(result.scalars().all())
    search_term = re.sub(
        r"^(dr|doctor|mr|mrs|ms)\.?\s+", "", provider_name.strip(), flags=re.IGNORECASE
    )
    matches = [p for p in providers if search_term.lower() in p.name.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        roster = ", ".join(p.name for p in providers) or "no bookable team members"
        return (
            f"No team member named '{provider_name}' can be booked here. "
            f"Bookable team members: {roster}. Ask the customer who they'd like to see."
        )
    return (
        f"More than one team member matches '{provider_name}': "
        f"{', '.join(p.name for p in matches)}. Ask the customer which one they mean."
    )


@tool
@serialize_session
async def get_availability(
    service_type: str,
    date_preference: str = "this week",
    for_reschedule: bool = False,
    provider_name: str | None = None,
) -> str:
    """Check available appointment slots for a service.

    Use after the customer has expressed interest in booking and you know the
    service type. Returns a list of open slots with provider name and times.

    Args:
        service_type: The service name (e.g. "AC Repair", "Furnace Tune-Up").
        date_preference: When the customer wants the appointment. Examples:
            "tomorrow", "this week", "next week", "2026-05-15".
        for_reschedule: Optional hint that the customer is moving an existing
            booking. The tool auto-detects this case anyway (any active booking
            on the conversation's lead is excluded from overlap), so this is
            purely diagnostic — safe to omit.
        provider_name: Optional. The team member the customer asked to see
            (e.g. "Dr. Gu", "Tanner"). Only that person's slots are returned.
            Omit when the customer has no preference.
    """
    from datetime import datetime, timedelta
    from uuid import UUID

    import pytz

    db = db_session.get()
    business_id = current_business_id.get()
    inputs = {
        "service_type": service_type,
        "date_preference": date_preference,
        "for_reschedule": for_reschedule,
        "provider_name": provider_name,
    }

    try:
        biz_uuid = UUID(business_id)

        # Resolve service name to catalog item.
        svc_result = await db.execute(
            select(ServiceCatalogItem).where(
                ServiceCatalogItem.business_id == biz_uuid,
                ServiceCatalogItem.name.ilike(f"%{service_type}%"),
            )
        )
        service = svc_result.scalars().first()

        if service is None:
            return f"No service matching '{service_type}' found in the catalog. Ask the customer to clarify."

        requested_provider_id: str | None = None
        if provider_name and provider_name.strip():
            requested_provider = await _resolve_requested_provider(db, biz_uuid, provider_name)
            if isinstance(requested_provider, str):
                await write_tool_log(
                    db=db,
                    business_id=business_id,
                    tool_name="get_availability",
                    input_data=inputs,
                    error=f"Unresolved provider_name: {provider_name}",
                )
                return requested_provider
            # Say why up front instead of "no times": the availability walk
            # drops providers without the service's required skills, so this
            # person would otherwise just come back with nothing open.
            if not provider_can_perform(requested_provider, service):
                await write_tool_log(
                    db=db,
                    business_id=business_id,
                    tool_name="get_availability",
                    input_data=inputs,
                    error=f"Provider lacks required skills: {requested_provider.name}",
                )
                return (
                    f"{requested_provider.name} doesn't do {service.name}. "
                    "Tell the customer that, and offer to check times with another "
                    "team member (call get_availability again without provider_name)."
                )
            requested_provider_id = str(requested_provider.id)

        business = await db.get(Business, biz_uuid)
        local_tz = pytz.timezone(business.timezone if business else "America/Los_Angeles")
        local_today = datetime.now(local_tz).date()
        parsed_dates = _parse_date_preference(date_preference, today=local_today)
        conv_id = current_conversation_id.get(None)
        local_start_hour, local_end_hour = _time_preference_bounds(date_preference)
        if parsed_dates is None:
            if (
                "that day" in date_preference.lower()
                or "same day" in date_preference.lower()
                or "that date" in date_preference.lower()
                or _exact_time_preference(date_preference) is not None
                or _relative_time_direction(date_preference) is not None
                or _is_latest_time_intent(date_preference)
                or _is_earliest_time_intent(date_preference)
                or local_start_hour is not None
                or local_end_hour is not None
            ):
                parsed_dates = await _last_offered_date_range(
                    conversation_id=conv_id,
                    service_name=service.name,
                )
        previous_intent = await _last_availability_intent(
            conversation_id=conv_id,
            service_name=service.name,
        )
        if parsed_dates is None:
            if local_start_hour is not None or local_end_hour is not None:
                await _save_last_availability_intent(
                    conversation_id=conv_id,
                    service_name=service.name,
                    date_preference=date_preference,
                    local_start_hour=local_start_hour,
                    local_end_hour=local_end_hour,
                )
            await write_tool_log(
                db=db,
                business_id=business_id,
                tool_name="get_availability",
                input_data=inputs,
                error=f"Unclear date_preference: {date_preference}",
            )
            return (
                f"I couldn't tell which date '{date_preference}' refers to. "
                "Ask the customer for a specific day, such as today, tomorrow, this week, or next Monday."
            )
        date_start, date_end = parsed_dates

        log.info(
            "get_availability.date_resolved",
            date_preference=date_preference,
            date_start=str(date_start),
            date_end=str(date_end),
            service=service.name,
        )

        from app.agents.adapters.native import NativeCalendarAdapter
        from app.agents.adapters.base import AvailabilityRequest

        adapter = NativeCalendarAdapter(db)

        # Auto-exclude this lead's existing active bookings from the overlap
        # check. If the customer has a booking and is asking about times, they
        # are almost certainly rescheduling — their own slot shouldn't block
        # itself or nearby times. The `for_reschedule` flag is kept as a hint
        # for clarity but is no longer load-bearing for correctness.
        exclude_booking_ids: tuple[str, ...] = ()
        # Who has the appointment being moved, if this is the same service.
        current_provider_id: str | None = None
        if conv_id:
            try:
                conv = await db.get(Conversation, UUID(conv_id))
            except ValueError:
                conv = None
            if conv and conv.lead_id:
                booking_rows = (
                    await db.execute(
                        select(
                            Booking.id,
                            Booking.start_time,
                            Booking.service_id,
                            Booking.provider_id,
                        ).where(
                            Booking.business_id == biz_uuid,
                            Booking.lead_id == conv.lead_id,
                            Booking.status == "scheduled",
                        )
                    )
                ).all()
                exclude_booking_ids = tuple(str(row.id) for row in booking_rows)
                if booking_rows:
                    # The latest one, which is the one reschedule_booking moves.
                    moving = max(booking_rows, key=lambda row: row.start_time)
                    if moving.service_id == service.id and moving.provider_id:
                        current_provider_id = str(moving.provider_id)
                # "Later this week" from a customer moving an appointment means
                # after that appointment's day; the plain range starts today
                # and re-offered the same day (calendar_reschedule eval).
                if booking_rows and _wants_a_later_day(date_preference):
                    booked_day = max(row.start_time for row in booking_rows).astimezone(local_tz)
                    day_after = booked_day.date() + timedelta(days=1)
                    if date_start < day_after:
                        date_start = day_after
                        date_end = max(date_end, day_after)
                        log.info(
                            "get_availability.later_than_booking",
                            date_start=str(date_start),
                            date_end=str(date_end),
                        )

        wants_earliest_time = _is_earliest_time_intent(date_preference)
        wants_latest_time = _is_latest_time_intent(date_preference)
        wants_more_times = _is_more_times_intent(date_preference) and not wants_earliest_time
        local_start_time = _exact_time_preference(date_preference)
        relative_direction = _relative_time_direction(date_preference)
        if (
            relative_direction
            and local_start_time is None
            and previous_intent.get("local_start_time")
        ):
            from datetime import time

            try:
                local_start_time = time.fromisoformat(previous_intent["local_start_time"])
            except (TypeError, ValueError):
                local_start_time = None
        if (
            not wants_earliest_time
            and not wants_latest_time
            and not wants_more_times
            and local_start_time is None
            and local_start_hour is None
            and local_end_hour is None
        ):
            wants_latest_time = bool(previous_intent.get("wants_latest_time"))
            wants_earliest_time = bool(previous_intent.get("wants_earliest_time"))
            if previous_intent.get("local_start_hour") is not None:
                local_start_hour = previous_intent.get("local_start_hour")
            if previous_intent.get("local_end_hour") is not None:
                local_end_hour = previous_intent.get("local_end_hour")
        if wants_earliest_time:
            wants_latest_time = False
        after_start_time = None
        if wants_more_times:
            after_start_time = await _last_offered_after_start_time(
                conversation_id=conv_id,
                service_name=service.name,
                date_start=date_start,
                date_end=date_end,
                local_tz=local_tz,
            )
        relative_anchor_time = local_start_time if relative_direction else None
        exact_local_start_time = None if relative_anchor_time else local_start_time
        # Uncapped: even the widest scan ("this week", the tool's default
        # date_preference) is only ~280 in-memory iterations, so capping it bought
        # nothing but a worse answer — a capped multi-day scan could only ever
        # report the first few hours of the first day, which is why "this week"
        # used to fall back to "more times may be open" instead of a real count.
        # A single named day was already enumerated in full before this change.
        lookup_limit = None
        raw_slots = await adapter.get_availability(
            AvailabilityRequest(
                business_id=business_id,
                service_id=str(service.id),
                date_range_start=date_start,
                date_range_end=date_end,
                limit=lookup_limit,
                local_start_hour=local_start_hour,
                local_end_hour=local_end_hour,
                local_start_time=exact_local_start_time,
                after_start_time=after_start_time,
                exclude_booking_ids=exclude_booking_ids,
                provider_id=requested_provider_id,
            )
        )
        if relative_anchor_time:
            raw_slots = [
                slot
                for slot in raw_slots
                if (
                    relative_direction != "before"
                    or slot.start.astimezone(local_tz).time() < relative_anchor_time
                )
                and (
                    relative_direction != "after"
                    or slot.start.astimezone(local_tz).time() > relative_anchor_time
                )
            ]
            raw_slots = sorted(
                raw_slots,
                key=lambda slot: abs(
                    _slot_start_minutes(slot, local_tz)
                    - (relative_anchor_time.hour * 60 + relative_anchor_time.minute)
                ),
            )
        else:
            raw_slots = sorted(
                raw_slots,
                key=lambda slot: (slot.start, slot.provider_name),
                reverse=wants_latest_time,
            )
        # Least-busy technician first when several are free at a time; see
        # _dedupe_slots_by_time.
        booked_minutes = await _booked_minutes_by_provider_day(
            db, business_id, date_start, date_end, local_tz
        )
        slots = _dedupe_slots_by_time(
            raw_slots, booked_minutes, local_tz, current_provider_id
        )

        fallback_date_start = None
        fallback_date_end = None
        fallback_raw_slots = []
        fallback_slots = []
        if not slots and date_start == date_end:
            fallback_date_start = date_start + timedelta(days=1)
            fallback_date_end = date_start + timedelta(days=7)
            fallback_after_start_time = None
            if wants_more_times:
                fallback_after_start_time = await _last_offered_after_start_time(
                    conversation_id=conv_id,
                    service_name=service.name,
                    date_start=fallback_date_start,
                    date_end=fallback_date_end,
                    local_tz=local_tz,
                )
            # Drop time-of-day constraint for fallback: the customer's primary request
            # failed, so we want the nearest available slot regardless of time of day.
            fallback_raw_slots = await adapter.get_availability(
                AvailabilityRequest(
                    business_id=business_id,
                    service_id=str(service.id),
                    date_range_start=fallback_date_start,
                    date_range_end=fallback_date_end,
                    limit=lookup_limit,
                    local_start_time=exact_local_start_time,
                    after_start_time=fallback_after_start_time,
                    exclude_booking_ids=exclude_booking_ids,
                    provider_id=requested_provider_id,
                )
            )
            if relative_anchor_time:
                fallback_raw_slots = [
                    slot
                    for slot in fallback_raw_slots
                    if (
                        relative_direction != "before"
                        or slot.start.astimezone(local_tz).time() < relative_anchor_time
                    )
                    and (
                        relative_direction != "after"
                        or slot.start.astimezone(local_tz).time() > relative_anchor_time
                    )
                ]
                fallback_raw_slots = sorted(
                    fallback_raw_slots,
                    key=lambda slot: abs(
                        _slot_start_minutes(slot, local_tz)
                        - (relative_anchor_time.hour * 60 + relative_anchor_time.minute)
                    ),
                )
            else:
                fallback_raw_slots = sorted(
                    fallback_raw_slots,
                    key=lambda slot: (slot.start, slot.provider_name),
                    reverse=wants_latest_time,
                )
            fallback_booked_minutes = await _booked_minutes_by_provider_day(
                db, business_id, fallback_date_start, fallback_date_end, local_tz
            )
            fallback_slots = _dedupe_slots_by_time(
                fallback_raw_slots, fallback_booked_minutes, local_tz, current_provider_id
            )

        if relative_direction == "near" and relative_anchor_time:
            slots = _balanced_near_slots(slots, relative_anchor_time, local_tz)
            fallback_slots = _balanced_near_slots(fallback_slots, relative_anchor_time, local_tz)
        elif relative_direction in ("before", "after") and relative_anchor_time:
            slots = slots[:2]
            fallback_slots = fallback_slots[:2]

        offered_slots = slots or fallback_slots
        response_slot_limit = 3 if relative_direction == "near" and relative_anchor_time else 2
        # Earliest/latest/around-a-clock-time requests are already narrowed to the
        # times the customer asked for — taking anything but the head of that list
        # would answer a different question. Everything else is a broad "what have
        # you got" and should show the day, not its first half hour.
        narrowed_to_requested_times = bool(
            relative_anchor_time or wants_earliest_time or wants_latest_time
        )
        visible_slots = (
            offered_slots[:response_slot_limit]
            if narrowed_to_requested_times
            else _spread_slots(offered_slots, response_slot_limit, local_tz)
        )
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="get_availability",
            input_data=inputs,
            output_data={
                "slots_found": len(slots),
                "provider_options_found": len(raw_slots),
                "duplicate_provider_options_hidden": len(raw_slots) - len(slots),
                "after_start_time": after_start_time.isoformat() if after_start_time else None,
                "local_start_time": local_start_time.isoformat() if local_start_time else None,
                "relative_direction": relative_direction,
                "wants_latest_time": wants_latest_time,
                "wants_earliest_time": wants_earliest_time,
                "fallback_date_start": str(fallback_date_start) if fallback_date_start else None,
                "fallback_date_end": str(fallback_date_end) if fallback_date_end else None,
                "fallback_slots_found": len(fallback_slots),
                "fallback_provider_options_found": len(fallback_raw_slots),
                "slots_returned": len(visible_slots),
                "slots_offered_total": len(offered_slots),
                "slot_labels": [
                    {
                        "label": slot.label(),
                        "provider": slot.provider_name,
                        "provider_id": slot.provider_id,
                        "start_time": slot.start.isoformat(),
                    }
                    for slot in visible_slots
                ],
            },
        )

        if not offered_slots:
            await _save_last_availability_intent(
                conversation_id=conv_id,
                service_name=service.name,
                date_preference=date_preference,
                date_start=date_start,
                date_end=date_end,
                wants_latest_time=wants_latest_time,
                wants_earliest_time=wants_earliest_time,
                local_start_time=local_start_time,
                local_start_hour=local_start_hour,
                local_end_hour=local_end_hour,
                relative_direction=relative_direction,
            )
            return f"No open slots found for {service.name} {date_preference}. Try a different time range or let the customer know you'll call back to schedule."

        await _save_last_offered_slots(
            conversation_id=current_conversation_id.get(None),
            service_name=service.name,
            date_preference=date_preference,
            slots=visible_slots,
            local_tz=local_tz,
            wants_latest_time=wants_latest_time,
            wants_earliest_time=wants_earliest_time,
            local_start_time=local_start_time,
            local_start_hour=local_start_hour,
            local_end_hour=local_end_hour,
            relative_direction=relative_direction,
        )

        # Include provider_id and ISO start_time so the agent can pass them
        # directly to create_booking without having to guess or invent values.
        # Never claim the listed slots are the only bookable ones: the list is capped
        # for the customer's benefit, not because the rest of the day is taken. Keep
        # the anti-hallucination guard (book only what the tool returned) and let the
        # coverage note below say how much of the day these two represent.
        lines = [
            f"Available slots for {service.name}:",
            "Only offer or book times this tool has returned — never invent a date or time.",
        ]
        if relative_direction == "near" and relative_anchor_time:
            lines.append(
                "Around/close-to request: present every numbered slot below to the customer, up to three options."
            )
        elif relative_direction in ("before", "after") and relative_anchor_time:
            lines.append(
                "Little earlier/later request: present every numbered slot below to the customer, up to two options."
            )
        if fallback_slots:
            if _is_today_preference(date_preference):
                lines.append(f"No slots are available on {date_start.strftime('%A %B %-d')}.")
            lines.append("Here are the next available slots:")
        for i, slot in enumerate(visible_slots, 1):
            lines.append(
                f"  {i}. {slot.label()} with {slot.provider_name}"
                f" | provider_id={slot.provider_id}"
                f" | start_time={slot.start.isoformat()}"
            )
        # Around/close-to and earliest/latest answers are deliberately narrowed to
        # the times asked for, so a count of "open times" would misdescribe them.
        if not narrowed_to_requested_times:
            coverage_note = _coverage_note(
                offered_slots,
                visible_slots,
                local_tz,
                complete=lookup_limit is None,
            )
            if coverage_note:
                lines.append(coverage_note)
        return "\n".join(lines)

    except Exception as exc:
        log.error("get_availability.error", error=str(exc))
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="get_availability",
            input_data=inputs,
            error=str(exc),
        )
        return f"Unable to check availability: {exc}"


async def _refuse_create_booking(
    db: Any, business_id: str, inputs: dict[str, Any], message: str
) -> str:
    """Record a create_booking refusal in tool_logs and return it for the model.

    Every early return must leave an audit row (tasks/lessons.md L9 rule 4);
    otherwise "did the tool even run?" has to be reconstructed from traces.

    Args:
        db: The request's AsyncSession.
        business_id: The current business id.
        inputs: The tool's arguments as the model sent them.
        message: The refusal text, returned to the model verbatim.

    Returns:
        ``message`` unchanged.
    """
    log.info("create_booking.refused", business_id=business_id, reason=message)
    await write_tool_log(
        db=db,
        business_id=business_id,
        tool_name="create_booking",
        input_data=inputs,
        error=message,
    )
    return message


@tool
@serialize_session
async def create_booking(
    lead_id: str,
    provider_id: str,
    service_type: str,
    start_time: str,
) -> str:
    """Confirm and create a booking after the customer has accepted a slot.

    Call this only after the customer has explicitly agreed to a specific slot.

    Args:
        lead_id: The lead ID returned by create_lead.
        provider_id: The provider ID from the slot returned by get_availability.
        service_type: The service name being booked.
        start_time: ISO 8601 datetime string for the appointment start (e.g. "2026-05-14T10:00:00-07:00").
    """
    from datetime import datetime, timedelta
    from uuid import UUID

    db = db_session.get()
    business_id = current_business_id.get()
    inputs = {
        "lead_id": lead_id,
        "provider_id": provider_id,
        "service_type": service_type,
        "start_time": start_time,
    }

    try:
        import re as _re

        biz_uuid = UUID(business_id)

        _UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

        # Agents sometimes pass extra context text alongside UUIDs (e.g. the
        # full create_lead response, or a mixed time+UUID string from misreading
        # slot output). Extract just the UUID portion for both arguments.
        raw_lead_id, raw_provider_id = lead_id, provider_id
        m = _re.search(_UUID_RE, lead_id, _re.I)
        if m:
            lead_id = m.group()
        m = _re.search(_UUID_RE, provider_id, _re.I)
        if m:
            provider_id = m.group()

        conversation_id = current_conversation_id.get(None)
        conversation_lead_id = None
        if conversation_id:
            try:
                conv = await db.get(Conversation, UUID(conversation_id))
                conversation_lead_id = str(conv.lead_id) if conv and conv.lead_id else None
            except ValueError:
                conversation_lead_id = None

        if not _re.fullmatch(_UUID_RE, lead_id, _re.I):
            if conversation_lead_id:
                log.info(
                    "create_booking.lead_id_fallback",
                    raw_lead_id=raw_lead_id,
                    fallback_lead_id=conversation_lead_id,
                    conversation_id=conversation_id,
                )
                lead_id = conversation_lead_id
            else:
                return await _refuse_create_booking(
                    db,
                    business_id,
                    inputs,
                    "Unable to create booking: lead_id must be the UUID returned by "
                    "create_lead. Call create_lead first, then pass its lead_id to "
                    "create_booking.",
                )
        elif conversation_lead_id and conversation_lead_id != lead_id:
            log.info(
                "create_booking.lead_id_mismatch_fallback",
                raw_lead_id=raw_lead_id,
                provided_lead_id=lead_id,
                fallback_lead_id=conversation_lead_id,
                conversation_id=conversation_id,
            )
            lead_id = conversation_lead_id

        if not _re.fullmatch(_UUID_RE, provider_id, _re.I):
            return await _refuse_create_booking(
                db,
                business_id,
                inputs,
                "Unable to create booking: provider_id must be copied from the "
                "accepted get_availability slot.",
            )

        lead = await db.get(Lead, UUID(lead_id))
        if lead is None or lead.business_id != biz_uuid:
            log.warning(
                "create_booking.invalid_lead_id",
                raw_lead_id=raw_lead_id,
                lead_id=lead_id,
                business_id=business_id,
                conversation_id=conversation_id,
            )
            return await _refuse_create_booking(
                db,
                business_id,
                inputs,
                "Unable to create booking: lead_id must be the UUID returned by "
                "create_lead for this customer. Call create_lead first, then pass "
                "that returned lead_id to create_booking.",
            )

        # Refuse if this lead already has an active scheduled booking — that's
        # almost always a "should have rescheduled" bug. Caller should switch
        # to reschedule_booking. Without this guard, duplicate bookings end up
        # on the calendar (the original is never freed).
        existing = await _active_booking_for_lead(db, biz_uuid, UUID(lead_id))
        if existing is not None:
            log.warning(
                "create_booking.duplicate_blocked",
                lead_id=lead_id,
                existing_booking_id=str(existing.id),
            )
            return await _refuse_create_booking(
                db,
                business_id,
                inputs,
                "Unable to create booking: this customer already has an active "
                "appointment. To change the time, call reschedule_booking with the "
                "new start_time instead — create_booking would leave a duplicate "
                "on the calendar.",
            )

        provider = await db.get(Provider, UUID(provider_id))
        if provider is None or provider.business_id != biz_uuid:
            log.warning(
                "create_booking.invalid_provider_id",
                raw_provider_id=raw_provider_id,
                provider_id=provider_id,
                business_id=business_id,
            )
            return await _refuse_create_booking(
                db,
                business_id,
                inputs,
                "Unable to create booking: provider_id must be copied from the "
                "accepted get_availability slot for this business.",
            )

        # Resolve service for duration.
        svc_result = await db.execute(
            select(ServiceCatalogItem).where(
                ServiceCatalogItem.business_id == biz_uuid,
                ServiceCatalogItem.name.ilike(f"%{service_type}%"),
            )
        )
        service = svc_result.scalars().first()
        if service is None:
            return await _refuse_create_booking(
                db,
                business_id,
                inputs,
                f"Unable to create booking: no service matching '{service_type}' "
                "was found. Ask the customer to clarify the service and call "
                "get_availability again.",
            )
        duration_min = service.duration_min if service else 60

        business = await db.get(Business, biz_uuid)
        tz_name = business.timezone if business else "America/Los_Angeles"

        import pytz

        local_tz = pytz.timezone(tz_name)
        start_dt = datetime.fromisoformat(start_time)
        if start_dt.tzinfo is None:
            start_dt = local_tz.localize(start_dt)
        end_dt = start_dt + timedelta(minutes=duration_min)

        log.info(
            "create_booking.args",
            raw_lead_id=raw_lead_id,
            lead_id=lead_id,
            raw_provider_id=raw_provider_id,
            provider_id=provider_id,
            service_type=service_type,
            duration_min=duration_min,
            start_time=start_time,
            start_utc=start_dt.astimezone(pytz.UTC).isoformat(),
            end_utc=end_dt.astimezone(pytz.UTC).isoformat(),
            start_local=start_dt.astimezone(local_tz).strftime("%a %b %-d %-I:%M %p %Z"),
            end_local=end_dt.astimezone(local_tz).strftime("%a %b %-d %-I:%M %p %Z"),
            business_tz=tz_name,
        )

        customer_id = str(lead.customer_id) if lead and lead.customer_id else None

        from app.agents.adapters.native import NativeCalendarAdapter
        from app.agents.adapters.base import AvailabilityRequest
        from app.adapters.booking.factory import get_booking_adapter
        from app.adapters.booking.base import BookingPayload as AdapterBookingPayload

        native_adapter = NativeCalendarAdapter(db)
        local_start = start_dt.astimezone(local_tz)
        valid_slots = await native_adapter.get_availability(
            AvailabilityRequest(
                business_id=business_id,
                service_id=str(service.id),
                date_range_start=local_start.date(),
                date_range_end=local_start.date(),
            )
        )
        selected_start_utc = start_dt.astimezone(pytz.UTC)
        slot_is_available = any(
            slot.provider_id == provider_id
            and slot.start.astimezone(pytz.UTC) == selected_start_utc
            for slot in valid_slots
        )
        if not slot_is_available:
            log.warning(
                "create_booking.slot_not_available",
                business_id=business_id,
                lead_id=lead_id,
                provider_id=provider_id,
                service_id=str(service.id),
                service_name=service.name,
                requested_start_utc=selected_start_utc.isoformat(),
                requested_start_local=local_start.strftime("%a %b %-d %-I:%M %p %Z"),
                available_slot_count=len(valid_slots),
            )
            return await _refuse_create_booking(
                db,
                business_id,
                inputs,
                "Unable to create booking: that selected time is not currently available. "
                "Please call get_availability again and offer one of the returned slots.",
            )

        # Generate the conversation summary BEFORE the adapter call so the
        # Google Calendar event description (built inside the adapter) picks it
        # up on first sync. Without this ordering, GCal events would always
        # render without the summary for the booking we just created.
        if lead:
            try:
                from app.agents.summarize import ensure_lead_summary

                await ensure_lead_summary(db, lead)
            except Exception as exc:
                log.warning("create_booking.summary_error", lead_id=lead_id, error=str(exc))

        booking_adapter = await get_booking_adapter(db, biz_uuid)
        result = await booking_adapter.create_booking(
            AdapterBookingPayload(
                business_id=biz_uuid,
                lead_id=UUID(lead_id) if lead_id else None,
                customer_id=UUID(customer_id) if customer_id else None,
                service_id=service.id,
                provider_id=UUID(provider_id),
                start_time=start_dt,
                end_time=end_dt,
            )
        )
        log.info(
            "db.booking.insert",
            business_id=business_id,
            booking_id=result.booking_id,
            lead_id=lead_id,
            customer_id=customer_id,
            service_id=str(service.id),
            service_name=service.name,
            provider_id=provider_id,
            start_utc=start_dt.astimezone(pytz.UTC).isoformat(),
            end_utc=end_dt.astimezone(pytz.UTC).isoformat(),
            start_local=start_dt.astimezone(local_tz).strftime("%a %b %-d %-I:%M %p %Z"),
            end_local=end_dt.astimezone(local_tz).strftime("%a %b %-d %-I:%M %p %Z"),
            external_system="native",
            sync_status=result.sync_status,
        )

        # Advance the lead stage.
        if lead:
            set_lead_stage(lead, "booked")
            log.info(
                "db.lead.stage_update",
                lead_id=lead_id,
                stage=lead.stage,
                booking_id=result.booking_id,
            )

        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="create_booking",
            input_data=inputs,
            output_data={"booking_id": str(result.booking_id)},
        )

        if business is not None:
            customer = await db.get(Customer, UUID(customer_id)) if customer_id else None
            who = f" for {customer.name}" if customer and customer.name else ""
            when = local_start.strftime("%a %b %-d at %-I:%M %p")
            await notify_owner(
                db,
                business,
                "booking",
                f"{business.name}: New booking{who} - {service_type} on {when}.",
                conversation_id=conversation_id,
            )

        # Format confirmation in business local time so the agent quotes the
        # correct day name and hour to the customer. We deliberately do NOT
        # include the booking UUID here — it confuses the LLM into passing it
        # as `lead_id` on a later reschedule/cancel. The booking_id is still
        # logged to tool_logs and `db.booking.insert` for ops.
        import pytz

        log.info("agent.create_booking", booking_id=result.booking_id)
        return (
            f"Booking confirmed. "
            f"Appointment: {service_type} on {local_start.strftime('%A %B %-d at %-I:%M %p')}. "
            "The business has been notified. No confirmation text or email is sent to "
            "the customer, so do not tell them one is coming."
        )

    except Exception as exc:
        log.error("create_booking.error", error=str(exc))
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="create_booking",
            input_data=inputs,
            error=str(exc),
        )
        return f"Unable to create booking: {exc}"


async def _active_booking_for_lead(db, biz_uuid, lead_uuid):
    """Return the latest scheduled booking for a lead, or None.

    Used by reschedule/cancel tools so the agent never has to handle booking
    UUIDs directly — it always operates against the lead it just created or is
    currently working with.
    """
    stmt = (
        select(Booking)
        .where(
            Booking.business_id == biz_uuid,
            Booking.lead_id == lead_uuid,
            Booking.status == "scheduled",
        )
        .order_by(Booking.start_time.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


@tool
@serialize_session
async def reschedule_booking(
    lead_id: str,
    new_start_time: str,
) -> str:
    """Move this customer's existing booking to a new time.

    Use when the customer asks to change, move, or reschedule their
    appointment. Do NOT call create_booking for a change — that creates a
    second appointment and leaves the original on the calendar.

    Call get_availability first to confirm the new slot is open, then pass the
    exact start_time from that slot.

    Args:
        lead_id: The lead UUID returned by create_lead.
        new_start_time: ISO 8601 datetime string for the new appointment start
            (e.g. "2026-05-26T14:00:00-07:00"). Copy exactly from
            get_availability output.
    """
    from datetime import datetime
    from uuid import UUID
    import re as _re
    import pytz

    db = db_session.get()
    business_id = current_business_id.get()
    inputs = {"lead_id": lead_id, "new_start_time": new_start_time}

    try:
        biz_uuid = UUID(business_id)

        # Strip surrounding text the agent might pass alongside the UUID.
        _UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        raw_lead_id = lead_id
        m = _re.search(_UUID_RE, lead_id, _re.I)
        if m:
            lead_id = m.group()

        # Resolve the conversation's lead up front so we can fall back to it
        # both for malformed UUIDs AND for the (more common) case where the
        # agent passed a well-formed UUID that belongs to something else —
        # typically the booking_id leaked by a prior create_booking response.
        conv_id = current_conversation_id.get(None)
        conversation_lead_id: str | None = None
        if conv_id:
            try:
                conv = await db.get(Conversation, UUID(conv_id))
            except ValueError:
                conv = None
            if conv and conv.lead_id:
                conversation_lead_id = str(conv.lead_id)

        if not _re.fullmatch(_UUID_RE, lead_id, _re.I):
            if conversation_lead_id:
                lead_id = conversation_lead_id
            else:
                return (
                    "Unable to reschedule: lead_id must be the UUID returned by "
                    "create_lead. Call create_lead first."
                )

        booking = await _active_booking_for_lead(db, biz_uuid, UUID(lead_id))
        # If the lookup missed AND the agent gave us a well-formed UUID that
        # isn't the conversation's actual lead, retry against the conversation
        # lead. This catches the common confusion of passing the booking_id
        # from create_booking's confirmation as lead_id. Mirrors the mismatch
        # fallback in create_booking.
        if booking is None and conversation_lead_id and conversation_lead_id != lead_id:
            log.info(
                "reschedule_booking.lead_id_mismatch_fallback",
                raw_lead_id=raw_lead_id,
                provided_lead_id=lead_id,
                fallback_lead_id=conversation_lead_id,
                conversation_id=conv_id,
            )
            lead_id = conversation_lead_id
            booking = await _active_booking_for_lead(db, biz_uuid, UUID(lead_id))
        if booking is None:
            return (
                "Unable to reschedule: no active booking found for this customer. "
                "If they don't have an existing appointment, use create_booking instead."
            )

        business = await db.get(Business, biz_uuid)
        tz_name = business.timezone if business else "America/Los_Angeles"
        local_tz = pytz.timezone(tz_name)

        start_dt = datetime.fromisoformat(new_start_time)
        if start_dt.tzinfo is None:
            start_dt = local_tz.localize(start_dt)

        duration = booking.end_time - booking.start_time
        end_dt = start_dt + duration

        # Validate the new slot the same way create_booking does — otherwise
        # reschedule can land outside provider working hours. Exclude this
        # booking so it doesn't block itself as an overlap.
        from app.agents.adapters.native import NativeCalendarAdapter
        from app.agents.adapters.base import AvailabilityRequest

        native_adapter = NativeCalendarAdapter(db)
        local_start = start_dt.astimezone(local_tz)
        valid_slots = await native_adapter.get_availability(
            AvailabilityRequest(
                business_id=business_id,
                service_id=str(booking.service_id),
                date_range_start=local_start.date(),
                date_range_end=local_start.date(),
                exclude_booking_ids=(str(booking.id),),
            )
        )
        selected_start_utc = start_dt.astimezone(pytz.UTC)
        # get_availability shows one provider per time (deduped), so the slot
        # the customer picked may have been offered with someone else. Keep the
        # current provider when they're free; otherwise hand the booking to a
        # provider who is (the customer accepted that slot as offered).
        open_slots_at_time = [
            slot for slot in valid_slots if slot.start.astimezone(pytz.UTC) == selected_start_utc
        ]
        chosen_slot = next(
            (s for s in open_slots_at_time if s.provider_id == str(booking.provider_id)),
            open_slots_at_time[0] if open_slots_at_time else None,
        )
        if chosen_slot is None:
            log.warning(
                "reschedule_booking.slot_not_available",
                business_id=business_id,
                lead_id=lead_id,
                booking_id=str(booking.id),
                provider_id=str(booking.provider_id),
                requested_start_utc=selected_start_utc.isoformat(),
                requested_start_local=local_start.strftime("%a %b %-d %-I:%M %p %Z"),
                available_slot_count=len(valid_slots),
            )
            return (
                "Unable to reschedule: that time is not available. "
                "Call get_availability with for_reschedule=true and offer one of the returned slots."
            )
        provider_changed = chosen_slot.provider_id != str(booking.provider_id)

        from app.adapters.booking.factory import get_booking_adapter
        from app.adapters.booking.base import ReschedulePayload

        adapter = await get_booking_adapter(db, biz_uuid)
        result = await adapter.reschedule_booking(
            booking.id,
            ReschedulePayload(
                start_time=start_dt,
                end_time=end_dt,
                provider_id=UUID(chosen_slot.provider_id) if provider_changed else None,
            ),
        )

        log.info(
            "db.booking.reschedule",
            business_id=business_id,
            booking_id=str(result.booking_id),
            lead_id=lead_id,
            provider_id=chosen_slot.provider_id,
            provider_changed=provider_changed,
            new_start_utc=start_dt.astimezone(pytz.UTC).isoformat(),
            new_end_utc=end_dt.astimezone(pytz.UTC).isoformat(),
            sync_status=result.sync_status,
        )
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="reschedule_booking",
            input_data=inputs,
            output_data={"booking_id": str(result.booking_id)},
        )

        local_start = start_dt.astimezone(local_tz)
        return (
            f"Booking rescheduled (ID: {result.booking_id}). "
            f"New time: {local_start.strftime('%A %B %-d at %-I:%M %p')} "
            # Always named: the slot may have been offered with someone else, and the
            # agent then told the customer the wrong technician (2026-12-13).
            f"with {chosen_slot.provider_name}."
        )

    except Exception as exc:
        log.error("reschedule_booking.error", error=str(exc))
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="reschedule_booking",
            input_data=inputs,
            error=str(exc),
        )
        return f"Unable to reschedule booking: {exc}"


@tool
@serialize_session
async def cancel_booking(
    lead_id: str,
    reason: str | None = None,
) -> str:
    """Cancel this customer's existing booking.

    Use when the customer explicitly asks to cancel their appointment.

    Args:
        lead_id: The lead UUID returned by create_lead.
        reason: Optional short reason for the cancellation (e.g. "customer
            request").
    """
    from uuid import UUID
    import re as _re

    db = db_session.get()
    business_id = current_business_id.get()
    inputs = {"lead_id": lead_id, "reason": reason}

    try:
        biz_uuid = UUID(business_id)

        _UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        raw_lead_id = lead_id
        m = _re.search(_UUID_RE, lead_id, _re.I)
        if m:
            lead_id = m.group()

        # Resolve the conversation's lead up front for both the malformed-UUID
        # path AND the wrong-but-well-formed UUID path (typically the
        # booking_id leaked by a prior create_booking response). Mirrors
        # reschedule_booking and create_booking.
        conv_id = current_conversation_id.get(None)
        conversation_lead_id: str | None = None
        if conv_id:
            try:
                conv = await db.get(Conversation, UUID(conv_id))
            except ValueError:
                conv = None
            if conv and conv.lead_id:
                conversation_lead_id = str(conv.lead_id)

        if not _re.fullmatch(_UUID_RE, lead_id, _re.I):
            if conversation_lead_id:
                lead_id = conversation_lead_id
            else:
                return "Unable to cancel: lead_id must be the UUID returned by create_lead."

        booking = await _active_booking_for_lead(db, biz_uuid, UUID(lead_id))
        if booking is None and conversation_lead_id and conversation_lead_id != lead_id:
            log.info(
                "cancel_booking.lead_id_mismatch_fallback",
                raw_lead_id=raw_lead_id,
                provided_lead_id=lead_id,
                fallback_lead_id=conversation_lead_id,
                conversation_id=conv_id,
            )
            lead_id = conversation_lead_id
            booking = await _active_booking_for_lead(db, biz_uuid, UUID(lead_id))
        if booking is None:
            return "Unable to cancel: no active booking found for this customer."

        from app.adapters.booking.factory import get_booking_adapter

        adapter = await get_booking_adapter(db, biz_uuid)
        result = await adapter.cancel_booking(booking.id, reason=reason or "customer request")

        log.info(
            "db.booking.cancel",
            business_id=business_id,
            booking_id=str(result.booking_id),
            lead_id=lead_id,
            reason=result.reason,
        )
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="cancel_booking",
            input_data=inputs,
            output_data={"booking_id": str(result.booking_id)},
        )
        return f"Booking cancelled (ID: {result.booking_id})."

    except Exception as exc:
        log.error("cancel_booking.error", error=str(exc))
        await write_tool_log(
            db=db,
            business_id=business_id,
            tool_name="cancel_booking",
            input_data=inputs,
            error=str(exc),
        )
        return f"Unable to cancel booking: {exc}"
