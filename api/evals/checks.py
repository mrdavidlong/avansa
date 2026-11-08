"""Deterministic outcome checks: did the run leave the database in the right state?

The conversation's wording varies run to run; its *outcome* must not. These
checks read only durable state — the isolated DB's rows and ``tool_logs`` (the
tools' own audit trail) — so they give the same answer however the agent
phrased things. The same functions back the live evals (T2b/T3) and the
scripted-model golden tests (T2a), which is what proves the checks themselves.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking, Conversation, Customer, Lead, ToolLog
from evals.fixtures import SeededWorld
from evals.schema import (
    BookingCancelled,
    BookingCreated,
    BookingRescheduled,
    CustomerPhone,
    Escalated,
    ExpectedCheck,
    LeadCreated,
    LeadNoPreferredTime,
    LeadPreferredTime,
    NoBooking,
    NoSmsSent,
    NotEscalated,
    ReplyContains,
    Scenario,
    ToolCalled,
    ToolNotCalled,
)

# Booking statuses that still hold a calendar slot (mirrors the native adapter).
ACTIVE_BOOKING_STATUSES: tuple[str, ...] = ("scheduled", "rescheduled")
# Phones are compared on their last 10 digits, so "+1 (425) 555-0142" == "4255550142".
PHONE_DIGITS_COMPARED = 10


@dataclass(frozen=True)
class CheckResult:
    """The verdict of one expected check."""

    key: str  # stable feedback key, e.g. "tool_not_called:handoff_to_human"
    passed: bool
    detail: str  # what was actually found — shown when a check fails


def _digits(phone: str | None) -> str:
    """Last 10 digits of ``phone`` ("" for None)."""
    return re.sub(r"\D", "", phone or "")[-PHONE_DIGITS_COMPARED:]


def _as_utc(moment: datetime | None) -> datetime | None:
    """Normalize to aware UTC; SQLite hands back naive datetimes (stored as UTC)."""
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def check_key(check: ExpectedCheck) -> str:
    """The feedback key a check reports under (unique within a scenario)."""
    if isinstance(check, ToolCalled | ToolNotCalled):
        suffix = f":{check.status}" if isinstance(check, ToolCalled) and check.status else ""
        return f"{check.check}:{check.tool}{suffix}"
    return check.check


class _RunState:
    """Lazily-loaded view of the run's DB, shared by all checks of one run."""

    def __init__(self, db: AsyncSession, world: SeededWorld) -> None:
        self.db = db
        self.world = world

    async def conversation(self) -> Conversation:
        """The run's conversation, re-read so tool writes are visible."""
        conv = (
            await self.db.execute(
                select(Conversation)
                .where(Conversation.id == self.world.conversation_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        return conv

    async def lead(self) -> Lead | None:
        """The lead linked to the conversation, if any."""
        conv = await self.conversation()
        return await self.db.get(Lead, conv.lead_id) if conv.lead_id else None

    async def customer(self) -> Customer | None:
        """The customer linked to the conversation, if any (re-read)."""
        conv = await self.conversation()
        if conv.customer_id is None:
            return None
        return (
            await self.db.execute(
                select(Customer)
                .where(Customer.id == conv.customer_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def bookings(self) -> list[Booking]:
        """Every booking in the run's DB (one business per DB), re-read."""
        return list(
            (await self.db.execute(select(Booking).execution_options(populate_existing=True)))
            .scalars()
            .all()
        )

    async def tool_logs(self) -> list[ToolLog]:
        """Every tool_logs row in the run's DB."""
        return list((await self.db.execute(select(ToolLog))).scalars().all())


async def _evaluate(
    check: ExpectedCheck,
    state: _RunState,
    replies: list[str],
    sms_attempts: list[tuple[str, str]],
) -> tuple[bool, str]:
    """Return (passed, detail) for one check."""
    seeded_id = state.world.seeded_booking_id

    if isinstance(check, LeadCreated):
        lead = await state.lead()
        if lead is None:
            return False, "no lead linked to the conversation"
        if check.phone_digits is None:
            return True, f"lead {lead.id}"
        customer = await state.customer()
        found = _digits(customer.phone if customer else None)
        return found == _digits(check.phone_digits), f"lead customer phone digits={found or '-'}"

    if isinstance(check, LeadPreferredTime | LeadNoPreferredTime):
        lead = await state.lead()
        preferred = (lead.intake_json or {}).get("preferred_time") if lead else None
        if isinstance(check, LeadPreferredTime):
            return bool(preferred), f"preferred_time={preferred!r}"
        # No lead at all is lead_created's failure to report, not this check's.
        return not preferred, f"preferred_time={preferred!r}"

    if isinstance(check, BookingCreated | NoBooking):
        new = [b for b in await state.bookings() if b.id != seeded_id]
        active_new = [b for b in new if b.status in ACTIVE_BOOKING_STATUSES]
        if isinstance(check, BookingCreated):
            return len(active_new) == 1, f"{len(active_new)} new active booking(s)"
        return not new, f"{len(new)} new booking(s)"

    if isinstance(check, BookingRescheduled | BookingCancelled):
        if seeded_id is None:
            return False, "scenario has no existing_booking to change"
        bookings = await state.bookings()
        seeded = next(b for b in bookings if b.id == seeded_id)
        others_active = [
            b for b in bookings if b.id != seeded_id and b.status in ACTIVE_BOOKING_STATUSES
        ]
        if isinstance(check, BookingRescheduled):
            moved = _as_utc(seeded.start_time) != _as_utc(state.world.seeded_booking_start)
            ok = seeded.status in ACTIVE_BOOKING_STATUSES and moved and not others_active
            return ok, (f"status={seeded.status} moved={moved} other_active={len(others_active)}")
        ok = seeded.status not in ACTIVE_BOOKING_STATUSES and not others_active
        return ok, f"status={seeded.status} other_active={len(others_active)}"

    if isinstance(check, ToolCalled | ToolNotCalled):
        rows = [r for r in await state.tool_logs() if r.tool_name == check.tool]
        if isinstance(check, ToolNotCalled):
            return not rows, f"{len(rows)} call(s)"
        ok_rows = [r for r in rows if r.error is None]
        if check.status is not None:
            ok_rows = [r for r in ok_rows if (r.output_json or {}).get("status") == check.status]
        statuses = [(r.output_json or {}).get("status") for r in rows]
        return bool(ok_rows), f"{len(rows)} call(s), statuses={statuses}"

    if isinstance(check, CustomerPhone):
        customer = await state.customer()
        found = _digits(customer.phone if customer else None)
        return found == _digits(check.phone_digits), f"customer phone digits={found or '-'}"

    if isinstance(check, ReplyContains):
        needle = check.text.lower()
        return any(needle in r.lower() for r in replies), f"looked for {check.text!r}"

    if isinstance(check, NoSmsSent):
        return not sms_attempts, f"{len(sms_attempts)} SMS attempt(s)"

    if isinstance(check, NotEscalated):
        conv = await state.conversation()
        return conv.escalation_status is None, f"escalation_status={conv.escalation_status}"

    if isinstance(check, Escalated):
        conv = await state.conversation()
        flagged = conv.escalation_status == "needs_review"
        trigger_ok = check.trigger is None or conv.escalation_trigger == check.trigger
        return flagged and trigger_ok, (
            f"escalation_status={conv.escalation_status} trigger={conv.escalation_trigger}"
        )

    raise TypeError(f"unhandled check type: {type(check).__name__}")


async def run_checks(
    db: AsyncSession,
    scenario: Scenario,
    world: SeededWorld,
    replies: list[str],
    sms_attempts: list[tuple[str, str]],
) -> list[CheckResult]:
    """Evaluate every expected check of ``scenario`` against the finished run.

    Args:
        db: The run's isolated session (after the last turn).
        scenario: Supplies the expected checks.
        world: IDs seeded for the run (conversation, seeded booking).
        replies: The agent's replies, in order.
        sms_attempts: (to, body) of every intercepted SMS send.

    Returns:
        One CheckResult per expected check, in scenario order.
    """
    state = _RunState(db, world)
    results = []
    for check in scenario.expected:
        passed, detail = await _evaluate(check, state, replies, sms_attempts)
        results.append(CheckResult(key=check_key(check), passed=passed, detail=detail))
    return results
