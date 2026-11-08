"""The scheduler: jobs that run at a set time, kept in the `scheduled_tasks` table.

Why: some work can't happen inside the request that asks for it. An
escalation nobody claimed gets re-alerted 10 minutes later, an after-hours
alert's text waits until the business opens, a reminder goes out 24 hours
before a booking, transcripts are purged after 7 days
(docs/plans/escalation.md, PRD §8.5). So it's job-agnostic: a job is a
`kind` with a handler registered by the code that owns it.

How it runs: `run_forever`, started by the app's lifespan, wakes every
`POLL_INTERVAL` and runs each due task once, oldest first. A task is
claimed (`running`) and committed before its handler starts, so it never
runs twice. A task found `running` at startup was cut off by a restart and
is marked `lost`, never retried: a job that texts or calls someone could
otherwise do it twice. The exception is a kind registered
`rerun_if_cut_off` whose task had committed nothing yet (`note_committed`):
it goes back to `pending` and runs again, a little late instead of never.
Every handler checks again that its job still applies, so nothing needs
cancelling when things change; the task just reports `skipped`.

Ported from the Avansa assistant's scheduler (avansa-assistant
`api/app/assistant/scheduler.py`), chosen over Railway cron and Supabase
pg_cron on 2026-11-08: no new service or extension, and it runs the same
in prod, local dev and the SQLite test suite (docs/ARCHITECTURE.md,
"Scheduled jobs").

One process only: run it in the single API process that serves traffic
(`settings.scheduler_enabled`). `FOR UPDATE SKIP LOCKED` keeps two loops
from running the same task, but a second process's startup would mark the
first one's running task as `lost`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.models import ScheduledTask

log = structlog.get_logger()

# How often due tasks are looked for. A job due at 9:05:00 runs by 9:05:30.
POLL_INTERVAL = timedelta(seconds=30)
# The most tasks run in one wake-up; the rest wait for the next, so one
# backlog (e.g. after downtime) can't keep a wake-up running indefinitely.
BATCH_SIZE = 20
# A running task's `outcome` once its handler has committed an effect (a
# text sent and recorded, the next run scheduled): from then on a restart
# loses it instead of running it again.
COMMITTED = "committed"


@dataclass(frozen=True)
class DueTask:
    """A task whose time has come, as its handler gets it (read before the handler runs)."""

    id: UUID
    business_id: UUID | None  # the business it's for; None for a job across all businesses
    run_at: datetime  # when it was due (UTC); a handler may refuse to act when far past it
    payload: dict[str, Any]  # what the scheduling code saved for the handler's check


@dataclass(frozen=True)
class Outcome:
    """What a handler did: ran its job, or found nothing to do."""

    status: Literal["done", "skipped"]
    note: str  # one line for the logs and the row: "re-alert sent", "already claimed"


Handler = Callable[[DueTask], Awaitable[Outcome]]
# Key: a task's `kind`; value: the function that runs it.
_handlers: dict[str, Handler] = {}
# The kinds whose task, cut off by a restart before it committed anything,
# is run again rather than lost (`register(..., rerun_if_cut_off=True)`).
_rerun_if_cut_off: set[str] = set()


def register(kind: str, handler: Handler, *, rerun_if_cut_off: bool = False) -> None:
    """Make `handler` run every due task of `kind`. Called once, when the owning module loads.

    Args:
        kind: The job's name, at most 40 characters (the column's width).
        handler: Async function taking a `DueTask` and returning an `Outcome`.
            It opens and commits its own session.
        rerun_if_cut_off: True for a job that is safe to repeat until it has
            done something, and that calls `note_committed` in the same commit
            as its first effect. A task a restart cut off before that commit
            runs again at startup instead of being lost.

    Raises:
        ValueError: another handler already has `kind` (two modules picked one name).
    """
    if _handlers.get(kind, handler) is not handler:
        raise ValueError(f"A scheduler handler for {kind!r} is already registered")
    _handlers[kind] = handler
    if rerun_if_cut_off:
        _rerun_if_cut_off.add(kind)


async def note_committed(session: AsyncSession, task_id: UUID) -> None:
    """Record, in the caller's transaction, that this running task has had an effect.

    Why: a `rerun_if_cut_off` job is safe to run again after a restart only
    if nothing it did was saved. Written in the same commit as its first
    effect, so the two are saved together or not at all. The scheduler
    overwrites `outcome` when the task finishes.

    Args:
        session: The handler's open session; the handler commits.
        task_id: The running task (`DueTask.id`).
    """
    await session.execute(
        update(ScheduledTask)
        .where(ScheduledTask.id == task_id, ScheduledTask.status == "running")
        .values(outcome=COMMITTED)
        .execution_options(synchronize_session=False)
    )


async def schedule(
    session: AsyncSession,
    kind: str,
    run_at: datetime,
    payload: dict[str, Any],
    business_id: UUID | None = None,
) -> ScheduledTask:
    """Add a pending task.

    Args:
        session: Open session; the caller commits, so the task is saved with
            whatever caused it (or not at all).
        kind: A registered job name. Not checked here: a kind whose handler
            is gone by run time is marked `failed`.
        run_at: When it's due. Must be timezone-aware.
        payload: What the handler needs, JSON-serializable.
        business_id: The business it's for; None for a job across all businesses.

    Returns:
        The new row (flushed, so it has an id).

    Raises:
        ValueError: `run_at` has no timezone. Postgres would read it as UTC
            and SQLite as local time, so the job would run at different times.
    """
    if run_at.tzinfo is None:
        raise ValueError("run_at must be timezone-aware")
    # Stored as UTC: SQLite (the test suite) keeps the wall time and drops the zone.
    run_at = run_at.astimezone(UTC)
    task = ScheduledTask(business_id=business_id, kind=kind, run_at=run_at, payload=payload)
    session.add(task)
    await session.flush()
    log.info("scheduler.task_scheduled", task_id=str(task.id), kind=kind, run_at=run_at.isoformat())
    return task


async def run_due(now: datetime | None = None) -> int:
    """Run every task due by `now` (up to `BATCH_SIZE`), oldest first, and record each outcome.

    Each task is claimed in its own short transaction just before it runs,
    then finished, before the next is claimed. Why one at a time: a restart
    (every deploy) marks whatever is `running` as `lost`. Claiming a whole
    batch up front would lose every task claimed behind a slow one; this way
    only the task actually cut off is affected.

    A handler that raises is logged as `scheduler.task_failed` and its task
    marked `failed`; the others still run. A kind with no handler (code
    removed while a task waited) is marked `failed` too.

    Args:
        now: The current time, timezone-aware; None means now.

    Returns:
        How many tasks ran.
    """
    now = (now or datetime.now(UTC)).astimezone(UTC)
    ran = 0
    while ran < BATCH_SIZE:
        claimed = await _claim_next(now)
        if claimed is None:
            break
        kind, task = claimed
        await _finish(task.id, *await _run_one(kind, task))
        ran += 1
    return ran


async def _claim_next(now: datetime) -> tuple[str, DueTask] | None:
    """Mark the oldest task due by `now` as `running` and commit; returns its (kind, task), or None when none is due."""
    async with AsyncSessionLocal() as session:
        row = await session.scalar(
            select(ScheduledTask)
            .where(ScheduledTask.status == "pending", ScheduledTask.run_at <= now)
            .order_by(ScheduledTask.run_at, ScheduledTask.id)
            .limit(1)
            # Another loop (should one ever run) skips rows this one holds.
            # Ignored by SQLite, which has no row locks.
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return None
        task = DueTask(row.id, row.business_id, _aware(row.run_at), dict(row.payload or {}))
        kind = row.kind
        row.status = "running"
        await session.commit()
        return kind, task


def _aware(moment: datetime) -> datetime:
    """A stored time as timezone-aware UTC (SQLite returns naive datetimes)."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


async def _run_one(kind: str, task: DueTask) -> tuple[str, str]:
    """Run one claimed task's handler; returns its (status, note), "failed" with the error if it raised."""
    handler = _handlers.get(kind)
    if handler is None:
        log.error("scheduler.no_handler", task_id=str(task.id), kind=kind)
        return "failed", f"no handler for {kind}"
    try:
        outcome = await handler(task)
    except Exception as exc:
        # A failing job must not stop the others: record it on the row and in
        # the logs, where it's visible, and move on.
        log.exception("scheduler.task_failed", task_id=str(task.id), kind=kind, error=str(exc))
        return "failed", str(exc) or type(exc).__name__
    log.info(
        "scheduler.task_ran",
        task_id=str(task.id),
        kind=kind,
        status=outcome.status,
        note=outcome.note,
    )
    return outcome.status, outcome.note


async def _finish(task_id: UUID, status: str, note: str) -> None:
    """Record a task's end: its status, what happened, and when."""
    async with AsyncSessionLocal() as session:
        task = await session.get(ScheduledTask, task_id)
        if task is not None:
            task.status, task.outcome, task.finished_at = status, note, datetime.now(UTC)
            await session.commit()


async def mark_lost() -> int:
    """Settle tasks left `running` by the last process: run again if safe, else `lost`. Run once at startup.

    | The task | What happens |
    |---|---|
    | a `rerun_if_cut_off` kind that committed nothing | back to `pending`, so the next poll runs it; logged `scheduler.task_rerun` |
    | anything else | `lost`, logged as the error `scheduler.task_lost` |

    Why not retry everything: the process stopped mid-job, so a text or a
    call may already have gone out, and sending it twice is worse than
    missing it once. The error log makes a lost task visible.

    Returns:
        How many were marked `lost` (the ones run again aren't counted).
    """
    async with AsyncSessionLocal() as session:
        cut_off = (
            (await session.execute(select(ScheduledTask).where(ScheduledTask.status == "running")))
            .scalars()
            .all()
        )
        lost = 0
        for task in cut_off:
            if task.kind in _rerun_if_cut_off and task.outcome != COMMITTED:
                log.warning("scheduler.task_rerun", task_id=str(task.id), kind=task.kind)
                task.status, task.outcome = "pending", None
                continue
            log.error("scheduler.task_lost", task_id=str(task.id), kind=task.kind)
            task.status, task.outcome = "lost", "cut off by a restart"
            task.finished_at = datetime.now(UTC)
            lost += 1
        await session.commit()
        return lost


async def run_forever() -> None:
    """Settle tasks cut off by a restart, then run due tasks every `POLL_INTERVAL` until cancelled at shutdown.

    Started by the app's lifespan. A wake-up that crashes (the database
    unreachable for a moment) is logged as `scheduler.poll_crashed` and the
    next one runs as usual, so the scheduler never stops for good.
    """
    try:
        await mark_lost()
    except Exception as exc:
        log.exception("scheduler.mark_lost_crashed", error=str(exc))
    while True:
        # Sleep first, so a deploy's health check answers before any job runs.
        await asyncio.sleep(POLL_INTERVAL.total_seconds())
        try:
            await run_due()
        except Exception as exc:
            log.exception("scheduler.poll_crashed", error=str(exc))
