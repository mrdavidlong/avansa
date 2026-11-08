"""Tests for the in-process scheduler (app.services.scheduler).

Runs against the suite's in-memory SQLite database: the scheduler's sessions
are pointed at the test engine, and each test registers its own handlers.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models import ScheduledTask
from app.services import scheduler
from app.services.scheduler import DueTask, Outcome

# A fixed "now" so due/not-due is decided by the test, not the wall clock.
NOW = datetime(2026, 11, 8, 18, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _scheduler_on_test_db(engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Point the scheduler's sessions at the test engine and give each test an empty handler registry."""
    monkeypatch.setattr(
        scheduler, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )
    monkeypatch.setattr(scheduler, "_handlers", {})
    monkeypatch.setattr(scheduler, "_rerun_if_cut_off", set())
    yield


async def _add(db, kind: str, run_at: datetime, **fields) -> ScheduledTask:
    """Insert a task row directly (bypassing `schedule`) and commit it.

    The id is read before returning: once a later `_reload` expires the
    session, touching an attribute would lazy-load outside async IO.
    """
    task = ScheduledTask(kind=kind, run_at=run_at, payload=fields.pop("payload", {}), **fields)
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return task


async def _reload(db, task_id: uuid.UUID) -> ScheduledTask:
    """Read a task's current row, bypassing the session's cached copy."""
    db.expire_all()
    return await db.scalar(select(ScheduledTask).where(ScheduledTask.id == task_id))


async def test_schedule_stores_a_pending_task_in_utc(db, business_id) -> None:
    """A task scheduled at 10:00 Pacific is saved pending, for its business, at 18:00 UTC."""
    pacific = datetime(2026, 11, 8, 10, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

    task = await scheduler.schedule(
        db, "escalation_realert", pacific, {"conversation_id": "c1"}, business_id=business_id
    )
    await db.commit()

    saved = await _reload(db, task.id)
    assert saved.status == "pending"
    assert saved.business_id == business_id
    assert saved.payload == {"conversation_id": "c1"}
    assert scheduler._aware(saved.run_at) == NOW


async def test_schedule_rejects_a_time_without_a_timezone(db) -> None:
    """A naive run_at would be read differently by Postgres and SQLite, so it raises ValueError."""
    with pytest.raises(ValueError, match="timezone-aware"):
        await scheduler.schedule(db, "escalation_realert", datetime(2026, 11, 8, 10, 0), {})


async def test_run_due_runs_due_tasks_oldest_first_and_leaves_future_ones(db) -> None:
    """Two due tasks (inserted newest first) run in due-time order; a task due later stays pending."""
    order: list[str] = []

    async def handler(task: DueTask) -> Outcome:
        order.append(task.payload["name"])
        return Outcome("done", f"ran {task.payload['name']}")

    scheduler.register("job", handler)
    newer_id = (await _add(db, "job", NOW - timedelta(minutes=1), payload={"name": "newer"})).id
    older_id = (await _add(db, "job", NOW - timedelta(minutes=5), payload={"name": "older"})).id
    future_id = (await _add(db, "job", NOW + timedelta(minutes=1), payload={"name": "future"})).id

    ran = await scheduler.run_due(NOW)

    assert ran == 2
    assert order == ["older", "newer"]
    assert (await _reload(db, older_id)).status == "done"
    assert (await _reload(db, newer_id)).outcome == "ran newer"
    assert (await _reload(db, future_id)).status == "pending"


@pytest.mark.parametrize(
    ("outcome", "expected_status"),
    [
        pytest.param(Outcome("done", "re-alert sent"), "done", id="handler-did-the-job"),
        pytest.param(Outcome("skipped", "already claimed"), "skipped", id="nothing-left-to-do"),
    ],
)
async def test_run_due_records_the_handlers_outcome(
    db, outcome: Outcome, expected_status: str
) -> None:
    """Whatever the handler reports (done or skipped) is saved as the row's status and note, with a finish time."""

    async def handler(_task: DueTask) -> Outcome:
        return outcome

    scheduler.register("job", handler)
    task = await _add(db, "job", NOW)

    await scheduler.run_due(NOW)

    saved = await _reload(db, task.id)
    assert saved.status == expected_status
    assert saved.outcome == outcome.note
    assert saved.finished_at is not None


async def test_a_failing_handler_is_marked_failed_and_the_next_task_still_runs(db) -> None:
    """One handler raises: its task is failed with the error text, and the task after it still runs."""

    async def broken(_task: DueTask) -> Outcome:
        raise RuntimeError("Twilio unreachable")

    async def fine(_task: DueTask) -> Outcome:
        return Outcome("done", "ok")

    scheduler.register("broken", broken)
    scheduler.register("fine", fine)
    bad_id = (await _add(db, "broken", NOW - timedelta(minutes=2))).id
    good_id = (await _add(db, "fine", NOW - timedelta(minutes=1))).id

    ran = await scheduler.run_due(NOW)

    assert ran == 2
    failed = await _reload(db, bad_id)
    assert (failed.status, failed.outcome) == ("failed", "Twilio unreachable")
    assert (await _reload(db, good_id)).status == "done"


async def test_a_task_whose_kind_has_no_handler_is_marked_failed(db) -> None:
    """A task left behind after its handler's code was removed fails with "no handler" instead of blocking the queue."""
    task = await _add(db, "retired_job", NOW)

    await scheduler.run_due(NOW)

    saved = await _reload(db, task.id)
    assert (saved.status, saved.outcome) == ("failed", "no handler for retired_job")


async def test_run_due_stops_at_the_batch_size(db) -> None:
    """With more tasks due than BATCH_SIZE, one wake-up runs exactly BATCH_SIZE and leaves the rest pending."""

    async def handler(_task: DueTask) -> Outcome:
        return Outcome("done", "ok")

    scheduler.register("job", handler)
    for minute in range(scheduler.BATCH_SIZE + 3):
        await _add(db, "job", NOW - timedelta(minutes=minute))

    ran = await scheduler.run_due(NOW)

    assert ran == scheduler.BATCH_SIZE
    db.expire_all()
    pending = (
        await db.scalars(select(ScheduledTask).where(ScheduledTask.status == "pending"))
    ).all()
    assert len(pending) == 3


async def test_the_handler_gets_the_tasks_business_and_payload(db, business_id) -> None:
    """A task for a business reaches its handler with that business_id, its payload, and its due time in UTC."""
    seen: list[DueTask] = []

    async def handler(task: DueTask) -> Outcome:
        seen.append(task)
        return Outcome("done", "ok")

    scheduler.register("job", handler)
    await _add(db, "job", NOW, business_id=business_id, payload={"conversation_id": "c1"})

    await scheduler.run_due(NOW)

    assert len(seen) == 1
    assert seen[0].business_id == business_id
    assert seen[0].payload == {"conversation_id": "c1"}
    assert seen[0].run_at == NOW


@pytest.mark.parametrize(
    ("rerun_if_cut_off", "outcome_before_restart", "expected_status"),
    [
        pytest.param(False, None, "lost", id="ordinary-job-is-lost"),
        pytest.param(True, None, "pending", id="rerun-safe-job-that-did-nothing-runs-again"),
        pytest.param(
            True, scheduler.COMMITTED, "lost", id="rerun-safe-job-that-already-acted-is-lost"
        ),
    ],
)
async def test_mark_lost_settles_tasks_cut_off_by_a_restart(
    db, rerun_if_cut_off: bool, outcome_before_restart: str | None, expected_status: str
) -> None:
    """A task still "running" at startup is lost, unless its kind is rerun-safe and it hadn't committed an effect."""

    async def handler(_task: DueTask) -> Outcome:
        return Outcome("done", "ok")

    scheduler.register("job", handler, rerun_if_cut_off=rerun_if_cut_off)
    task = await _add(db, "job", NOW, status="running", outcome=outcome_before_restart)

    lost = await scheduler.mark_lost()

    saved = await _reload(db, task.id)
    assert saved.status == expected_status
    assert lost == (1 if expected_status == "lost" else 0)


async def test_note_committed_marks_a_running_task_inside_the_handlers_transaction(db) -> None:
    """A handler that calls note_committed and commits leaves the running task's outcome as COMMITTED."""
    task = await _add(db, "job", NOW, status="running")

    await scheduler.note_committed(db, task.id)
    await db.commit()

    assert (await _reload(db, task.id)).outcome == scheduler.COMMITTED


def test_register_refuses_a_second_handler_for_the_same_kind() -> None:
    """Two modules picking one kind name is a bug: re-registering the same handler is fine, a different one raises."""

    async def first(_task: DueTask) -> Outcome:
        return Outcome("done", "first")

    async def second(_task: DueTask) -> Outcome:
        return Outcome("done", "second")

    scheduler.register("job", first)
    scheduler.register("job", first)
    with pytest.raises(ValueError, match="already registered"):
        scheduler.register("job", second)


async def test_run_forever_keeps_polling_after_a_crashed_wake_up(monkeypatch) -> None:
    """The first poll raises (database blip); the loop logs it and polls again instead of stopping."""
    calls: list[int] = []
    second_poll = asyncio.Event()

    async def flaky_run_due() -> int:
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("database restarting")
        second_poll.set()
        return 0

    async def no_lost_tasks() -> int:
        return 0

    monkeypatch.setattr(scheduler, "POLL_INTERVAL", timedelta(seconds=0))
    monkeypatch.setattr(scheduler, "run_due", flaky_run_due)
    monkeypatch.setattr(scheduler, "mark_lost", no_lost_tasks)

    loop = asyncio.create_task(scheduler.run_forever())
    await asyncio.wait_for(second_poll.wait(), timeout=2)
    loop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loop

    assert len(calls) >= 2
