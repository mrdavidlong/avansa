"""Recording what happened to a lead: Booked / Quoted / Completed / Lost.

In three of the four booking modes the job happens outside Avansa, so the
only way to learn the outcome is the owner telling us with one tap
(docs/plans/contacts-and-campaigns.md, M3). These helpers keep a lead and its
bookings telling the same story:

- Marking a lead Completed marks its bookings that already started as completed.
- Marking a booking completed marks its lead Completed.

Cancellations aren't written back to the lead: bookings get cancelled from
several places (the AI's tool, the dashboard, Google Calendar sync), so the
Contacts page derives it instead (a booked lead whose bookings were all
cancelled or no-shows shows as Lead again; app/services/contacts.py).

None of this ever messages the customer.
"""

from __future__ import annotations

from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import LEAD_STAGES, LOST_REASONS, Booking, Lead

log = structlog.get_logger()


class LeadOutcomeError(ValueError):
    """An outcome that can't be recorded as given (e.g. Lost with no reason)."""


def set_lead_stage(lead: Lead, stage: str, now: datetime | None = None) -> None:
    """Change a lead's stage and stamp when it changed. No-op when it's already that stage.

    Args:
        lead: The lead.
        stage: One of LEAD_STAGES.
        now: The current time (tests pass a fixed one).

    Raises:
        LeadOutcomeError: an unknown stage.
    """
    if stage not in LEAD_STAGES:
        raise LeadOutcomeError(f"unknown lead stage {stage!r}")
    if lead.stage == stage:
        return
    lead.stage = stage
    lead.stage_changed_at = now or datetime.now(UTC)


async def record_lead_outcome(
    db: AsyncSession,
    lead: Lead,
    stage: str,
    lost_reason: str | None = None,
    lost_note: str | None = None,
    now: datetime | None = None,
) -> None:
    """Apply an owner's outcome tap to a lead.

    Args:
        db: The session; changes are flushed, not committed.
        lead: The lead (already checked to be the caller's tenant).
        stage: One of LEAD_STAGES.
        lost_reason: Required when `stage` is "lost" (one of LOST_REASONS);
            ignored otherwise.
        lost_note: Optional note for a lost lead; ignored otherwise.
        now: The current time (tests pass a fixed one).

    Raises:
        LeadOutcomeError: Lost without a known reason, or an unknown stage.
    """
    now = now or datetime.now(UTC)
    if stage == "lost":
        if lost_reason not in LOST_REASONS:
            raise LeadOutcomeError("Pick why the lead was lost.")
        lead.lost_reason = lost_reason
        lead.lost_note = (lost_note or "").strip() or None
    else:
        lead.lost_reason = None
        lead.lost_note = None
    set_lead_stage(lead, stage, now)

    if stage == "completed":
        # The visit happened: its booking shouldn't stay "scheduled" forever.
        # Only bookings that already started; a future one is a separate visit.
        started = (
            await db.execute(
                select(Booking).where(
                    Booking.lead_id == lead.id,
                    Booking.status == "scheduled",
                    Booking.start_time <= now,
                )
            )
        ).scalars()
        for booking in started:
            booking.status = "completed"
    await db.flush()
    log.info(
        "lead.outcome_recorded", lead_id=str(lead.id), stage=stage, lost_reason=lead.lost_reason
    )


async def complete_lead_for_booking(
    db: AsyncSession, booking: Booking, now: datetime | None = None
) -> None:
    """A booking was marked completed: mark its lead Completed too, unless it already is.

    Args:
        db: The session; flushed, not committed.
        booking: The booking just marked completed.
        now: The current time (tests pass a fixed one).
    """
    if booking.lead_id is None:
        return
    lead = await db.get(Lead, booking.lead_id)
    if lead is None or lead.stage == "completed":
        return
    lead.lost_reason = None
    lead.lost_note = None
    set_lead_stage(lead, "completed", now)
    await db.flush()
