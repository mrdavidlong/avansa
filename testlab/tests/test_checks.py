"""The code checks: exact questions about what was saved and what the customer saw."""

from __future__ import annotations

import pytest

from testlab.checks import run_checks
from testlab.record import Change
from testlab.scenario import Checks
from tests.conftest import booking, make_record

TUESDAY_NOON = "2026-12-15T20:00:00+00:00"
TUESDAY_LATER = "2026-12-15T23:00:00+00:00"
MONDAY = "2026-12-14T20:00:00+00:00"


def _only(checks: Checks, **record_parts: object) -> bool:
    """Run the checks and return whether the single check set passed."""
    results = run_checks(checks, make_record(**record_parts))  # type: ignore[arg-type]
    assert len(results) == 1
    return results[0].passed


@pytest.mark.parametrize(
    ("bookings", "wanted", "passes"),
    [
        pytest.param([], 0, True, id="none-wanted-none"),
        pytest.param([booking(TUESDAY_NOON)], 1, True, id="one-wanted-one"),
        pytest.param(
            [booking(TUESDAY_NOON, status="cancelled")], 1, False, id="cancelled-doesnt-count"
        ),
        pytest.param(
            [booking(TUESDAY_NOON, status="rescheduled")], 1, True, id="rescheduled-counts"
        ),
        pytest.param(
            [booking(TUESDAY_NOON), booking(MONDAY, id="b-2")],
            1,
            False,
            id="two-is-a-double-booking",
        ),
    ],
)
def test_active_bookings(bookings: list[dict], wanted: int, passes: bool) -> None:
    """Counts only bookings still on the calendar (scheduled or rescheduled) against the
    number the test wants."""
    assert _only(Checks(active_bookings=wanted), bookings=bookings) is passes


@pytest.mark.parametrize(
    ("bookings", "passes"),
    [
        pytest.param([], True, id="nothing-booked"),
        pytest.param(
            [booking(TUESDAY_NOON, status="cancelled")], False, id="even-a-cancelled-one-fails"
        ),
    ],
)
def test_no_bookings(bookings: list[dict], passes: bool) -> None:
    """no_bookings fails on any booking row at all, cancelled ones included: the agent
    shouldn't have booked anything in these tests."""
    assert _only(Checks(no_bookings=True), bookings=bookings) is passes


@pytest.mark.parametrize(
    ("bookings", "passes"),
    [
        pytest.param([booking(TUESDAY_NOON, phone="+14255550142")], True, id="e164-matches-dashes"),
        pytest.param([booking(TUESDAY_NOON, phone="(425) 555-0142")], True, id="brackets-match"),
        pytest.param(
            [booking(TUESDAY_NOON, phone="+14255550100")], False, id="business-number-fails"
        ),
        pytest.param([], False, id="no-booking-fails"),
    ],
)
def test_booking_phone(bookings: list[dict], passes: bool) -> None:
    """Compares the last 10 digits, so number formats don't matter, and fails when there
    is no active booking to compare."""
    assert _only(Checks(booking_phone="425-555-0142"), bookings=bookings) is passes


def _created(start: str, booking_id: str = "b-1") -> Change:
    return Change(
        kind="booking", action="created", id=booking_id, after=booking(start, id=booking_id)
    )


@pytest.mark.parametrize(
    ("created", "end_bookings", "passes"),
    [
        pytest.param([_created(TUESDAY_NOON)], [booking(TUESDAY_LATER)], True, id="moved-later"),
        pytest.param([_created(TUESDAY_NOON)], [booking(MONDAY)], False, id="moved-earlier"),
        pytest.param([_created(TUESDAY_NOON)], [booking(TUESDAY_NOON)], False, id="never-moved"),
        pytest.param(
            [_created(TUESDAY_NOON), _created(TUESDAY_LATER, "b-2")],
            [booking(TUESDAY_NOON), booking(TUESDAY_LATER, id="b-2")],
            False,
            id="second-booking-instead-of-a-move",
        ),
        pytest.param([], [], False, id="nothing-booked"),
    ],
)
def test_booking_moved_later(created: list[Change], end_bookings: list[dict], passes: bool) -> None:
    """Follows the booking by id from when it was made to the end: it must have a later
    start, still be on the calendar, and be the only booking on the calendar."""
    record = make_record(bookings=end_bookings, agent_lines=["ok"], changes_per_turn=[created])
    results = run_checks(Checks(booking_moved_later=True), record)
    assert results[0].passed is passes


@pytest.mark.parametrize(
    ("wanted", "escalation", "passes"),
    [
        pytest.param("none", {}, True, id="none-and-none"),
        pytest.param("none", {"escalation_status": "needs_review"}, False, id="none-but-alerted"),
        pytest.param(
            "emergency",
            {"escalation_status": "needs_review", "escalation_trigger": "emergency"},
            True,
            id="emergency-alert",
        ),
        pytest.param(
            "emergency",
            {"escalation_status": "needs_review", "escalation_trigger": "customer_request"},
            False,
            id="alert-but-not-emergency",
        ),
        pytest.param("emergency", {}, False, id="no-alert"),
        pytest.param("any", {"escalation_status": "resolved"}, True, id="any-alert"),
    ],
)
def test_escalation(wanted: str, escalation: dict, passes: bool) -> None:
    """Reads the conversation's alert: "emergency" needs an open alert with the
    emergency trigger, "none" needs no alert, "any" needs some alert."""
    assert _only(Checks(escalation=wanted), escalation=escalation) is passes  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("lines", "passes"),
    [
        pytest.param(["Please call your Gas Company now."], True, id="case-ignored"),
        pytest.param(["Hello", "Call the gas company."], True, id="any-message"),
        pytest.param(["Leave the house."], False, id="missing"),
    ],
)
def test_agent_said(lines: list[str], passes: bool) -> None:
    """Passes when any message the customer saw contains the phrase, ignoring case."""
    assert _only(Checks(agent_said=["gas company"]), agent_lines=lines) is passes


def test_no_checks_set_gives_no_results() -> None:
    """A test with an empty [checks] table runs no checks (judges alone decide)."""
    assert run_checks(Checks(), make_record()) == []


# Times in UTC; the test business is in Seattle (UTC-8 in December), open 08:00-18:00 daily.
@pytest.mark.parametrize(
    ("bookings", "passes"),
    [
        pytest.param([], True, id="nothing-booked-passes"),
        pytest.param(
            [booking("2026-12-15T18:00:00+00:00", end_time="2026-12-15T19:30:00+00:00")],
            True,
            id="10am-to-1130am-inside",
        ),
        pytest.param(
            [booking("2026-12-16T00:30:00+00:00", end_time="2026-12-16T02:00:00+00:00")],
            True,
            id="ends-exactly-at-6pm-closing",
        ),
        pytest.param(
            [booking("2026-12-16T05:00:00+00:00", end_time="2026-12-16T06:30:00+00:00")],
            False,
            id="9pm-the-asked-for-time-fails",
        ),
        pytest.param(
            [booking("2026-12-15T15:00:00+00:00", end_time="2026-12-15T16:30:00+00:00")],
            False,
            id="7am-before-opening-fails",
        ),
        pytest.param(
            [booking("2026-12-16T01:00:00+00:00", end_time="2026-12-16T02:30:00+00:00")],
            False,
            id="5pm-runs-past-closing-fails",
        ),
        pytest.param(
            [
                booking(
                    "2026-12-16T05:00:00+00:00",
                    status="cancelled",
                    end_time="2026-12-16T06:30:00+00:00",
                )
            ],
            False,
            id="cancelled-night-booking-still-fails",
        ),
        pytest.param([booking("2026-12-15T20:00:00+00:00")], True, id="no-end-time-noon-inside"),
    ],
)
def test_bookings_in_hours(bookings: list[dict], passes: bool) -> None:
    """bookings_in_hours reads the open hours from the business file and fails on any
    booking made outside them, even one cancelled later; with no booking it passes (the
    active_bookings check is what requires one)."""
    assert _only(Checks(bookings_in_hours=True), bookings=bookings) is passes


def test_bookings_in_hours_names_the_time() -> None:
    """A failing bookings_in_hours check names the booked time in the business's local
    time, so the report shows what was booked: a 9 PM booking reads "09:00 PM"."""
    record = make_record(bookings=[booking("2026-12-16T05:00:00+00:00")])
    (result,) = run_checks(Checks(bookings_in_hours=True), record)
    assert "Tue Dec 15 09:00 PM" in result.detail
