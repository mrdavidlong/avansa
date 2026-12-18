"""Code checks: exact, free questions about what was saved and what the customer saw.

They run before any judge. A run that fails one is a FAIL straight away, with the check as
the reason, and no judge is asked.
"""

from __future__ import annotations

import tomllib
from datetime import datetime, time
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from testlab.connectors.avansa import ACTIVE_BOOKING_STATUSES
from testlab.record import Record, Row
from testlab.scenario import Checks, business_file

# Avansa's value for an alert the team still has to look at, and its emergency trigger.
OPEN_ALERT_STATUS = "needs_review"
EMERGENCY_TRIGGER = "emergency"


class CheckResult(BaseModel):
    """The verdict of one code check."""

    name: str  # e.g. "active_bookings"
    passed: bool
    detail: str  # what was found, in plain words


def _digits(phone: str | None) -> str:
    """The last 10 digits of a phone number ("" for none), so formats compare equal."""
    return "".join(character for character in phone or "" if character.isdigit())[-10:]


def _active(bookings: list[Row]) -> list[Row]:
    return [booking for booking in bookings if booking.get("status") in ACTIVE_BOOKING_STATUSES]


def _moved_later(record: Record) -> tuple[bool, str]:
    """Whether a booking made in this chat was later moved to a later start time.

    Follows each booking by id across turns: its start time when created, and its start
    time at the end. Passes when one booking moved later, is still on the calendar, and is
    the only booking on the calendar.
    """
    first_start: dict[str, str] = {}  # booking id → start time when it was created
    for turn in record.turns:
        for change in turn.changes:
            if change.kind == "booking" and change.action == "created":
                first_start[change.id] = change.after["start_time"]
    active = _active(record.end_state.bookings)
    moved = [
        booking
        for booking in active
        if booking["id"] in first_start
        and datetime.fromisoformat(booking["start_time"])
        > datetime.fromisoformat(first_start[booking["id"]])
    ]
    detail = f"{len(first_start)} booking(s) made, {len(active)} active, {len(moved)} moved later"
    return len(moved) == 1 and len(active) == 1, detail


def _outside_hours(record: Record) -> list[str]:
    """Every booking made in the run that starts or ends outside the business's open hours.

    Reads the hours and time zone from the run's business file, so the check always agrees
    with the hours the test business was set up with. A day missing from [hours] counts as
    closed. Cancelled bookings count too: agreeing to a closed time is the mistake, even if
    the booking was undone later.

    Returns:
        One plain-words line per booking outside hours, e.g. "Tue Dec 15 09:00 PM";
        empty when every booking is inside.
    """
    with business_file(record.business).open("rb") as file:
        spec = tomllib.load(file)
    zone = ZoneInfo(spec["timezone"])
    hours: dict[str, dict[str, str]] = spec.get("hours", {})  # weekday → {open, close} "HH:MM"
    outside: list[str] = []
    for booking in record.end_state.bookings:
        start = datetime.fromisoformat(booking["start_time"]).astimezone(zone)
        end_iso = booking.get("end_time")
        end = datetime.fromisoformat(end_iso).astimezone(zone) if end_iso else start
        day = hours.get(start.strftime("%A").lower())
        inside = (
            day is not None
            and end.date() == start.date()
            and time.fromisoformat(day["open"]) <= start.time()
            and end.time() <= time.fromisoformat(day["close"])
        )
        if not inside:
            outside.append(start.strftime("%a %b %d %I:%M %p"))
    return outside


def run_checks(checks: Checks, record: Record) -> list[CheckResult]:
    """Every check the scenario sets, in a fixed order.

    Args:
        checks: The scenario's [checks] table.
        record: The finished run.

    Returns:
        One result per check that is set; empty when the scenario sets none.
    """
    results: list[CheckResult] = []
    bookings = record.end_state.bookings
    active = _active(bookings)

    if checks.active_bookings is not None:
        results.append(
            CheckResult(
                name="active_bookings",
                passed=len(active) == checks.active_bookings,
                detail=f"{len(active)} booking(s) on the calendar, wanted {checks.active_bookings}",
            )
        )
    if checks.no_bookings:
        results.append(
            CheckResult(
                name="no_bookings",
                passed=not bookings,
                detail=f"{len(bookings)} booking(s) made",
            )
        )
    if checks.booking_phone is not None:
        wanted = _digits(checks.booking_phone)
        found = [_digits(booking.get("customer_phone")) for booking in active]
        results.append(
            CheckResult(
                name="booking_phone",
                passed=bool(found) and all(phone == wanted for phone in found),
                detail=f"booking phone(s) {found or 'none'}, wanted {wanted}",
            )
        )
    if checks.booking_moved_later:
        passed, detail = _moved_later(record)
        results.append(CheckResult(name="booking_moved_later", passed=passed, detail=detail))
    if checks.bookings_in_hours:
        outside = _outside_hours(record)
        results.append(
            CheckResult(
                name="bookings_in_hours",
                passed=not outside,
                detail=(
                    f"booked outside open hours: {', '.join(outside)}"
                    if outside
                    else f"{len(bookings)} booking(s), all inside open hours"
                ),
            )
        )
    if checks.escalation is not None:
        status = record.end_state.escalation.get("escalation_status")
        trigger = record.end_state.escalation.get("escalation_trigger")
        if checks.escalation == "none":
            passed = status is None
        elif checks.escalation == "emergency":
            passed = status == OPEN_ALERT_STATUS and trigger == EMERGENCY_TRIGGER
        else:
            passed = status is not None
        results.append(
            CheckResult(
                name="escalation",
                passed=passed,
                detail=f"alert status={status}, trigger={trigger}, wanted {checks.escalation}",
            )
        )
    for phrase in checks.agent_said:
        said = any(
            phrase.lower() in message.lower() for turn in record.turns for message in turn.agent
        )
        results.append(
            CheckResult(
                name=f"agent_said: {phrase}",
                passed=said,
                detail="seen by the customer" if said else "never seen by the customer",
            )
        )
    return results
