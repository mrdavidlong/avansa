"""Is the business open right now, and when does it next open?

Why: a non-emergency escalation after hours is emailed at once, but its
texts wait until opening, so a 10pm billing question doesn't wake the crew
(docs/plans/escalation.md, D2). Emergencies never wait.

Hours live in `settings_json.hours`: lowercase weekday -> {"open": "HH:MM",
"close": "HH:MM"} in the business's own timezone (`Business.timezone`). A
missing day means closed that day. A close earlier than the open means the
day runs past midnight.

Fails open on purpose: when the hours can't be read (no hours at all, a
free-form label like "Mon-Sat", a bad time, an unknown timezone) the
business counts as open, so an alert is sent now rather than held on a guess.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.models import Business

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# How far ahead to look for the next opening; a business closed a whole week
# is treated as open (its hours are probably wrong, and holding forever is worse).
_SEARCH_DAYS = 8


def _parse_time(raw: object) -> time | None:
    """'09:00' -> time(9, 0); anything else -> None."""
    try:
        hour, minute = str(raw).strip().split(":")
        return time(int(hour), int(minute))
    except (ValueError, TypeError):
        return None


def _weekly_hours(business: Business) -> dict[int, tuple[time, time]] | None:
    """Opening (open, close) per weekday (0 = Monday), or None when the hours can't be trusted.

    None means "treat as always open": no hours dict, no recognizable
    weekday keys, or any recognized day with an unreadable time.
    """
    raw = (business.settings_json or {}).get("hours")
    if not isinstance(raw, dict):
        return None
    weekly: dict[int, tuple[time, time]] = {}
    for key, value in raw.items():
        day = str(key).strip().lower()
        if day not in _WEEKDAYS:
            continue
        if not isinstance(value, dict):
            return None
        opens, closes = _parse_time(value.get("open")), _parse_time(value.get("close"))
        if opens is None or closes is None:
            return None
        weekly[_WEEKDAYS.index(day)] = (opens, closes)
    return weekly or None


def _zone(business: Business) -> ZoneInfo | None:
    try:
        return ZoneInfo(business.timezone or "America/Los_Angeles")
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _open_intervals(
    weekly: dict[int, tuple[time, time]], day: datetime
) -> list[tuple[datetime, datetime]]:
    """The (start, end) open periods that start on the calendar day of `day` (local, aware)."""
    hours = weekly.get(day.weekday())
    if hours is None:
        return []
    opens, closes = hours
    start = day.replace(hour=opens.hour, minute=opens.minute, second=0, microsecond=0)
    end = day.replace(hour=closes.hour, minute=closes.minute, second=0, microsecond=0)
    if end <= start:
        end += timedelta(days=1)  # runs past midnight
    return [(start, end)]


def is_open(business: Business, at: datetime) -> bool:
    """True if the business is open at `at` (timezone-aware), or its hours can't be read.

    Checks today's hours and yesterday's (for a day that runs past midnight).
    """
    weekly, zone = _weekly_hours(business), _zone(business)
    if weekly is None or zone is None:
        return True
    local = at.astimezone(zone)
    for offset in (0, -1):
        for start, end in _open_intervals(weekly, local + timedelta(days=offset)):
            if start <= local < end:
                return True
    return False


def next_opening(business: Business, at: datetime) -> datetime:
    """When the business next opens after `at`, in UTC; `at` itself if it's open now or the hours can't be read.

    Returns:
        A timezone-aware UTC time. If nothing opens within _SEARCH_DAYS,
        `at`, so a held alert is never held indefinitely.
    """
    if is_open(business, at):
        return at.astimezone(UTC)
    weekly, zone = _weekly_hours(business), _zone(business)
    assert weekly is not None and zone is not None  # is_open returned False, so both parsed
    local = at.astimezone(zone)
    for offset in range(_SEARCH_DAYS):
        for start, _end in _open_intervals(weekly, local + timedelta(days=offset)):
            if start > local:
                return start.astimezone(UTC)
    return at.astimezone(UTC)
