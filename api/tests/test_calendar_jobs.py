"""Tests for the recurring Google Calendar watch renewal (app/services/calendar_jobs.py).

Google ends a calendar watch after at most 7 days; this job renews each one
that ends within 2 days, every 12 hours, so changes made in Google keep
reaching Avansa even on a quiet calendar (BACKLOG #11). Google itself is
stubbed: `_subscribe_gcal_push` is replaced by a fake that either hands out a
new channel (success) or leaves the old one (Google refused).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.integrations import watch_needs_renewal
from app.models import Business, Integration, ScheduledTask
from app.services import calendar_jobs, scheduler
from app.services.calendar_jobs import (
    CHECK_INTERVAL,
    WATCH_RENEWAL_KIND,
    ensure_watch_renewal_scheduled,
    renew_expiring_watches,
)
from app.services.scheduler import DueTask


def _expiry_ms(from_now: timedelta) -> int:
    """Google's watch end time (epoch milliseconds), `from_now` from the current time."""
    return int((datetime.now(UTC) + from_now).timestamp() * 1000)


def _due_task() -> DueTask:
    return DueTask(id=uuid.uuid4(), business_id=None, run_at=datetime.now(UTC), payload={})


@pytest.fixture(autouse=True)
def _job_uses_test_db(engine, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    """The job and scheduler open sessions on the test database, with a webhook URL set."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(calendar_jobs, "AsyncSessionLocal", factory)
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", factory)
    monkeypatch.setattr(calendar_jobs.settings, "webhook_url", "https://api.example.test")


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stub Google's watch call. Set `google["works"] = False` to make it refuse.

    `google["renewed"]` lists the business ids whose watch was (re)created.
    """
    state: dict[str, Any] = {"works": True, "renewed": []}

    async def _fake_subscribe(integration: Integration) -> None:
        if not state["works"]:
            return  # the real helper logs and swallows Google's error
        state["renewed"].append(integration.business_id)
        integration.push_config_json = {
            "channel_id": str(uuid.uuid4()),
            "resource_id": "res",
            "expiry_ms": _expiry_ms(timedelta(days=7)),
        }

    monkeypatch.setattr(calendar_jobs, "_subscribe_gcal_push", _fake_subscribe)
    return state


async def _calendar(db: AsyncSession, push_config: dict[str, Any] | None) -> Integration:
    """A business with Google Calendar connected and the given watch state."""
    business = Business(
        id=uuid.uuid4(), name="Test HVAC", timezone="UTC", vertical="hvac", plan="pilot"
    )
    integration = Integration(
        business_id=business.id,
        provider="google_calendar",
        access_token="token",
        push_config_json=push_config,
    )
    db.add_all([business, integration])
    await db.commit()
    return integration


async def _pending_checks(db: AsyncSession) -> list[ScheduledTask]:
    return list(
        (
            await db.scalars(
                select(ScheduledTask).where(
                    ScheduledTask.kind == WATCH_RENEWAL_KIND, ScheduledTask.status == "pending"
                )
            )
        ).all()
    )


@pytest.mark.parametrize(
    ("push_config", "expected"),
    [
        pytest.param(None, True, id="never-subscribed"),
        pytest.param({}, True, id="empty-config"),
        pytest.param({"expiry_ms": 0}, True, id="unknown-end"),
        pytest.param({"expiry_ms": _expiry_ms(timedelta(hours=-1))}, True, id="already-ended"),
        pytest.param({"expiry_ms": _expiry_ms(timedelta(days=1))}, True, id="ends-in-1-day"),
        pytest.param({"expiry_ms": _expiry_ms(timedelta(days=3))}, False, id="ends-in-3-days"),
        pytest.param({"expiry_ms": str(_expiry_ms(timedelta(days=6)))}, False, id="string-ms"),
    ],
)
def test_watch_needs_renewal(push_config: dict[str, Any] | None, expected: bool) -> None:
    """A watch is renewed when there is none, its end is unknown, or it ends
    within 2 days (ended ones too); one with 3+ days left is left alone."""
    assert watch_needs_renewal(push_config, datetime.now(UTC)) is expected


async def test_renews_watches_ending_soon_and_leaves_the_rest(db, google) -> None:
    """Three calendars: one ending tomorrow, one never subscribed, one with 5
    days left. The first two are renewed, the third isn't touched."""
    ending = await _calendar(db, {"channel_id": "old", "expiry_ms": _expiry_ms(timedelta(days=1))})
    never = await _calendar(db, None)
    healthy = await _calendar(db, {"channel_id": "ok", "expiry_ms": _expiry_ms(timedelta(days=5))})

    outcome = await renew_expiring_watches(_due_task())

    assert (outcome.status, outcome.note) == ("done", "renewed 2 of 2 expiring watches")
    assert set(google["renewed"]) == {ending.business_id, never.business_id}
    await db.refresh(ending)
    await db.refresh(healthy)
    assert ending.push_config_json["channel_id"] != "old"  # saved
    assert healthy.push_config_json["channel_id"] == "ok"


async def test_a_refused_renewal_is_counted_and_the_next_check_still_booked(db, google) -> None:
    """Google refuses (revoked access): the run reports 0 of 1 renewed, keeps
    the old watch data, and the next check is still booked to try again."""
    google["works"] = False
    integration = await _calendar(
        db, {"channel_id": "old", "expiry_ms": _expiry_ms(timedelta(hours=5))}
    )

    outcome = await renew_expiring_watches(_due_task())

    assert (outcome.status, outcome.note) == ("done", "renewed 0 of 1 expiring watches")
    await db.refresh(integration)
    assert integration.push_config_json["channel_id"] == "old"
    assert len(await _pending_checks(db)) == 1


async def test_nothing_to_renew_is_skipped_and_books_the_next_check_12_hours_out(
    db, google
) -> None:
    """Every watch has days left: the run is "skipped", and the next check is
    booked one CHECK_INTERVAL (12 hours) from now."""
    await _calendar(db, {"channel_id": "ok", "expiry_ms": _expiry_ms(timedelta(days=6))})
    before = datetime.now(UTC)

    outcome = await renew_expiring_watches(_due_task())

    assert outcome.status == "skipped"
    assert google["renewed"] == []
    (next_check,) = await _pending_checks(db)
    run_at = (
        next_check.run_at.replace(tzinfo=UTC)
        if next_check.run_at.tzinfo is None
        else next_check.run_at
    )
    assert before + CHECK_INTERVAL <= run_at <= datetime.now(UTC) + CHECK_INTERVAL


async def test_without_a_webhook_url_it_does_nothing_but_keeps_the_chain(
    db, google, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local dev without a tunnel (no WEBHOOK_URL): Google has nowhere to send
    changes, so nothing is renewed, but the next check is still booked."""
    monkeypatch.setattr(calendar_jobs.settings, "webhook_url", "")
    await _calendar(db, None)

    outcome = await renew_expiring_watches(_due_task())

    assert (outcome.status, outcome.note) == ("skipped", "WEBHOOK_URL not set")
    assert google["renewed"] == []
    assert len(await _pending_checks(db)) == 1


async def test_a_rerun_does_not_book_a_second_next_check(db, google) -> None:
    """A run repeated after a restart cut it off finds its successor already
    booked and doesn't add another, so there's only ever one chain."""
    await renew_expiring_watches(_due_task())
    await renew_expiring_watches(_due_task())

    assert len(await _pending_checks(db)) == 1


@pytest.mark.parametrize("already_pending", [False, True], ids=["none-pending", "one-pending"])
async def test_startup_books_a_check_only_if_none_is_pending(db, already_pending: bool) -> None:
    """At startup: with no check pending, one is booked to run now; with one
    already pending, nothing is added."""
    if already_pending:
        await scheduler.schedule(
            db, WATCH_RENEWAL_KIND, datetime.now(UTC) + timedelta(hours=3), payload={}
        )
        await db.commit()

    await ensure_watch_renewal_scheduled()

    assert len(await _pending_checks(db)) == 1


async def test_the_handler_is_registered_and_rerun_if_cut_off() -> None:
    """register_jobs() wires the kind to its handler, marked safe to rerun
    after a restart (renewing twice just replaces the channel again)."""
    calendar_jobs.register_jobs()

    assert scheduler._handlers[WATCH_RENEWAL_KIND] is renew_expiring_watches
    assert WATCH_RENEWAL_KIND in scheduler._rerun_if_cut_off
