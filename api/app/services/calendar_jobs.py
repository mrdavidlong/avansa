"""A recurring check that keeps every Google Calendar "watch" alive.

Why: when a technician moves or deletes a booking's event in Google
Calendar, Avansa finds out through a watch, a subscription that makes Google
call our webhook on every change (app/api/v1/integrations.py). Google ends a
watch after at most 7 days. Until now it was renewed only inside that
webhook, so a calendar with no changes in the watch's last 2 days, or a
change that arrived while the API was down, let it lapse. Nothing errored;
Avansa just stopped hearing about changes until the owner reconnected
Google, and the AI could book over a slot the technician had just filled
(BACKLOG #11).

How: one scheduler task (`WATCH_RENEWAL_KIND`) runs every
`CHECK_INTERVAL` across all businesses and renews each watch that ends
within the renewal window (the same rule the webhook uses). Each run books
the next one before doing any work, so a run that crashes can't end the
chain, and app startup books one if none is pending
(`ensure_watch_renewal_scheduled`), which restarts a chain that a restart
cut off.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.integrations import _subscribe_gcal_push, watch_needs_renewal
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models import Integration, ScheduledTask
from app.services import scheduler
from app.services.scheduler import DueTask, Outcome

log = structlog.get_logger()

WATCH_RENEWAL_KIND = "gcal_watch_renewal"

# How often the check runs. Well inside the 2-day renewal window, so a watch
# gets several chances to renew before it ends, even across a failed run.
CHECK_INTERVAL = timedelta(hours=12)


async def _book_check_unless_pending(session: AsyncSession, run_at: datetime) -> None:
    """Add a renewal check at `run_at` unless one is already waiting to run.

    Keeps exactly one chain: a run that a restart cut off is run again
    (rerun_if_cut_off) and would otherwise book a second successor, and
    startup would add another next to it. The caller commits.
    """
    pending = await session.scalar(
        select(ScheduledTask.id)
        .where(ScheduledTask.kind == WATCH_RENEWAL_KIND, ScheduledTask.status == "pending")
        .limit(1)
    )
    if pending is None:
        await scheduler.schedule(session, WATCH_RENEWAL_KIND, run_at, payload={})


async def renew_expiring_watches(task: DueTask) -> Outcome:
    """Renew every Google Calendar watch that ends soon (the scheduler's handler).

    Args:
        task: The due task; its payload is unused.

    Returns:
        "skipped" when WEBHOOK_URL isn't set (local dev without a tunnel:
        Google has nowhere to send changes) or no watch needs renewing;
        otherwise "done", noting how many of the expiring watches renewed.
        A renewal that fails (revoked Google access, Google down) is logged
        as `gcal.watch_renewal.failed` and retried on the next run; the
        others still go ahead.
    """
    async with AsyncSessionLocal() as session:
        # Book the next check first and commit it on its own, so this one
        # crashing or being cut off by a restart can't end the chain.
        await _book_check_unless_pending(session, datetime.now(UTC) + CHECK_INTERVAL)
        await session.commit()

        if not settings.webhook_url:
            return Outcome("skipped", "WEBHOOK_URL not set")

        integrations = (
            await session.scalars(
                select(Integration).where(Integration.provider == "google_calendar")
            )
        ).all()
        now = datetime.now(UTC)
        expiring = [i for i in integrations if watch_needs_renewal(i.push_config_json, now)]
        if not expiring:
            return Outcome("skipped", "no watch ends soon")

        renewed = 0
        for integration in expiring:
            old_channel = (integration.push_config_json or {}).get("channel_id")
            # Errors inside are logged and swallowed by design (the
            # connect flow relies on that), so a new channel id is how
            # success shows.
            await _subscribe_gcal_push(integration)
            new_channel = (integration.push_config_json or {}).get("channel_id")
            if new_channel and new_channel != old_channel:
                renewed += 1
                log.info("gcal.watch_renewal.renewed", business_id=str(integration.business_id))
            else:
                log.error(
                    "gcal.watch_renewal.failed",
                    business_id=str(integration.business_id),
                    note="Google refused or was unreachable; retried next run",
                )
        await session.commit()
        return Outcome("done", f"renewed {renewed} of {len(expiring)} expiring watches")


async def ensure_watch_renewal_scheduled() -> None:
    """Book a renewal check to run now, unless one is already pending.

    Called at startup. Restarts the chain when a deploy cut off a run that
    hadn't booked its successor yet, and starts it the first time this code
    ships. Errors are logged, not raised: the API must still start, and the
    next startup tries again.
    """
    try:
        async with AsyncSessionLocal() as session:
            await _book_check_unless_pending(session, datetime.now(UTC))
            await session.commit()
    except Exception as exc:
        log.exception("gcal.watch_renewal.schedule_failed", error=str(exc))


def register_jobs() -> None:
    """Register the renewal handler with the scheduler. Safe to call more than once.

    rerun_if_cut_off is safe here: renewing a watch twice just replaces the
    channel again (the old one is stopped first), and the handler commits
    nothing about the task itself.
    """
    scheduler.register(WATCH_RENEWAL_KIND, renew_expiring_watches, rerun_if_cut_off=True)
