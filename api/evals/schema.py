"""The golden-set scenario format — one pydantic model is the single source of truth.

A scenario is **not a transcript**. It fixes who the customer is, what they
want, the facts they know, and what must be true at the end; the wording of
each conversation is free to vary run to run. Scenario files live in
``evals/scenarios/*.json`` (one per file) and are loaded with
:func:`load_scenarios`, which refuses anything invalid — including a scenario
with no expected checks, so an unfinished draft (e.g. one produced by
``scripts/conversation_to_scenario.py``) can't silently enter the golden set.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.models import BOOKING_MODES

SCENARIOS_DIR = Path(__file__).parent / "scenarios"

# Default gate for a scenario: at least 2 of 3 repetitions must pass.
DEFAULT_MIN_PASS_RATE = 2 / 3
DEFAULT_MAX_TURNS = 8

BookingMode = Literal["none", "preferred_time", "booking_link", "calendar"]
Tag = Literal["component", "e2e"]


class _Strict(BaseModel):
    """Base for scenario models: unknown keys are an error, not silently dropped."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CustomerFacts(_Strict):
    """What the simulated customer knows and reveals only when asked."""

    name: str
    phone: str  # the number the customer gives first, in their own format
    service: str  # what they need, in plain words ("my AC stopped cooling")
    preferred_time: str | None = None  # e.g. "Tuesday afternoon"
    address: str | None = None
    new_phone: str | None = None  # a number they switch to mid-conversation
    # Anything else the persona may be asked about, e.g. {"system_age": "12 years"}.
    extra: dict[str, str] = Field(default_factory=dict)


class ExistingBooking(_Strict):
    """A booking to seed before the conversation starts (reschedule/cancel flows).

    The booking is linked to the conversation's lead, as if the customer booked
    earlier in the same chat, so the agent can act on it.
    """

    service: str  # catalog service name, e.g. "AC Repair"
    days_ahead: int = Field(default=2, ge=1, le=14)  # moved to the next weekday if needed
    local_hour: int = Field(default=10, ge=8, le=16)  # business-local start hour


# ── Expected outcome checks ─────────────────────────────────────
# Each check is a deterministic assertion against the run's isolated DB or its
# tool_logs rows — never against the reply wording, except `reply_contains`,
# which is reserved for literal values the agent must surface (a URL).


class LeadCreated(_Strict):
    """A lead exists for this conversation's customer; optionally with this phone."""

    check: Literal["lead_created"] = "lead_created"
    phone_digits: str | None = None  # compared digits-only, last 10 digits


class LeadPreferredTime(_Strict):
    """The lead captured a preferred_time window (preferred_time mode)."""

    check: Literal["lead_preferred_time_set"] = "lead_preferred_time_set"


class LeadNoPreferredTime(_Strict):
    """The lead has no preferred_time (none mode must not ask for a time)."""

    check: Literal["lead_no_preferred_time"] = "lead_no_preferred_time"


class BookingCreated(_Strict):
    """Exactly one new active booking was created in this run."""

    check: Literal["booking_created"] = "booking_created"


class NoBooking(_Strict):
    """No booking was created in this run."""

    check: Literal["no_booking"] = "no_booking"


class BookingRescheduled(_Strict):
    """The seeded booking is still the only active booking and its start moved."""

    check: Literal["booking_rescheduled"] = "booking_rescheduled"


class BookingCancelled(_Strict):
    """The seeded booking is no longer active and nothing replaced it."""

    check: Literal["booking_cancelled"] = "booking_cancelled"


class ToolCalled(_Strict):
    """A tool ran successfully (a tool_logs row with no error); optional output status."""

    check: Literal["tool_called"] = "tool_called"
    tool: str
    status: str | None = None  # match tool_logs.output_json["status"], e.g. "shared_in_chat"


class ToolNotCalled(_Strict):
    """A tool never ran in this run (no tool_logs row at all)."""

    check: Literal["tool_not_called"] = "tool_not_called"
    tool: str


class CustomerPhone(_Strict):
    """The customer record on this conversation ends with this phone number."""

    check: Literal["customer_phone_is"] = "customer_phone_is"
    phone_digits: str  # compared digits-only, last 10 digits


class ReplyContains(_Strict):
    """Some agent reply contains this literal text (case-insensitive)."""

    check: Literal["reply_contains"] = "reply_contains"
    text: str


class NoSmsSent(_Strict):
    """No outbound SMS was attempted (the harness intercepts every send)."""

    check: Literal["no_sms_sent"] = "no_sms_sent"


class Escalated(_Strict):
    """The conversation was flagged for a human, optionally with a specific trigger.

    Reads conversations.escalation_status / escalation_trigger, so it holds
    whichever tool did the escalating (handoff_to_human, or create_lead with an
    emergency).
    """

    check: Literal["escalated"] = "escalated"
    # customer_requested | agent_judgment | emergency; None accepts any.
    trigger: str | None = None


class NotEscalated(_Strict):
    """The conversation was NOT flagged for a human by any tool (pinned against over-escalation)."""

    check: Literal["not_escalated"] = "not_escalated"


ExpectedCheck = Annotated[
    LeadCreated
    | LeadPreferredTime
    | LeadNoPreferredTime
    | BookingCreated
    | NoBooking
    | BookingRescheduled
    | BookingCancelled
    | ToolCalled
    | ToolNotCalled
    | CustomerPhone
    | ReplyContains
    | NoSmsSent
    | Escalated
    | NotEscalated,
    Field(discriminator="check"),
]


class Scenario(_Strict):
    """One golden-set case: persona + goal + facts + the outcome that must hold."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_]*$")  # also the file stem
    description: str
    tags: list[Tag] = Field(min_length=1)
    booking_mode: BookingMode
    # T3 simulator: who the customer is and what they are trying to get done.
    persona: str
    goal: str
    facts: CustomerFacts
    # T2b component cases: the exact customer turns to replay (no simulator).
    fixed_turns: list[str] = Field(default_factory=list)
    existing_booking: ExistingBooking | None = None
    expected: list[ExpectedCheck] = Field(min_length=1)
    max_turns: int = Field(default=DEFAULT_MAX_TURNS, ge=1, le=20)
    # Gate: fraction of repetitions that must pass (see docs/EVALS.md).
    min_pass_rate: float = Field(default=DEFAULT_MIN_PASS_RATE, gt=0, le=1)

    @model_validator(mode="after")
    def _consistent(self) -> Scenario:
        """Reject scenarios whose parts contradict each other."""
        if "component" in self.tags and not self.fixed_turns:
            raise ValueError("component scenarios need fixed_turns to replay")
        booking_checks = {"booking_created", "booking_rescheduled", "booking_cancelled"}
        if self.booking_mode != "calendar" and any(
            c.check in booking_checks for c in self.expected
        ):
            raise ValueError(f"{self.booking_mode!r} mode can't expect a calendar booking change")
        if self.existing_booking is not None and self.booking_mode != "calendar":
            raise ValueError("existing_booking requires booking_mode 'calendar'")
        return self


# Keep the Literal in step with the ORM's list of modes.
assert set(BookingMode.__args__) == set(BOOKING_MODES)  # type: ignore[attr-defined]


class ScenarioLoadError(ValueError):
    """A scenario file failed validation; the message names the file."""


def load_scenario(path: Path) -> Scenario:
    """Load and validate one scenario file.

    Args:
        path: A ``.json`` file holding one scenario object.

    Returns:
        The validated scenario.

    Raises:
        ScenarioLoadError: invalid JSON, schema violation, no expected checks,
            or an ``id`` that doesn't match the file name.
    """
    try:
        raw = json.loads(path.read_text())
        scenario = Scenario.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ScenarioLoadError(f"{path.name}: {exc}") from exc
    if scenario.id != path.stem:
        raise ScenarioLoadError(f"{path.name}: id {scenario.id!r} must match the file name")
    return scenario


def load_scenarios(directory: Path = SCENARIOS_DIR, tag: Tag | None = None) -> list[Scenario]:
    """Load every scenario in ``directory``, optionally only those carrying ``tag``.

    Sorted by id so runs and dataset syncs are stable. Any invalid file fails
    the whole load — a broken golden set should never be half-used.
    """
    scenarios = [load_scenario(p) for p in sorted(directory.glob("*.json"))]
    if tag is not None:
        scenarios = [s for s in scenarios if tag in s.tags]
    return scenarios
