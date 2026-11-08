"""Tests for claiming escalations, re-alerts and after-hours holding (docs/plans/escalation.md, Phase 2.2).

Covers business hours (app.services.business_hours), claim links and the
claim page API (app.services.claims, app.api.v1.claims), the scheduling in
open_escalation, and the two scheduled jobs (app.services.escalation_jobs).
Sends are stubbed; nothing leaves the process.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import get_db
from app.main import app
from app.models import (
    AlertRecipient,
    Business,
    Conversation,
    Customer,
    EscalationClaimLink,
    Message,
    ScheduledTask,
    User,
)
from app.services import business_hours, escalation_jobs
from app.services.email import EmailResult
from app.services.escalation import HELD_ALERT_KIND, REALERT_AFTER, REALERT_KIND, open_escalation
from app.services.scheduler import DueTask
from app.services.sms import SmsResult

pytestmark = pytest.mark.asyncio

_PACIFIC = ZoneInfo("America/Los_Angeles")
# Monday-Friday 9-5, the default every business gets.
_WEEKDAY_HOURS = {
    day: {"open": "09:00", "close": "17:00"}
    for day in ("monday", "tuesday", "wednesday", "thursday", "friday")
}


@pytest.fixture(autouse=True)
def _schema_before_any_model(engine) -> None:  # noqa: ANN001
    """Create the schema before any model is built (see BACKLOG, "SQLite type swap is order-dependent")."""


def _local(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """A wall-clock time in Seattle, as an aware datetime."""
    return datetime(year, month, day, hour, minute, tzinfo=_PACIFIC)


def _business(hours: dict | None = None, timezone: str = "America/Los_Angeles") -> Business:
    settings_json = {} if hours is None else {"hours": hours}
    return Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        timezone=timezone,
        vertical="hvac",
        plan="standard",
        settings_json=settings_json,
    )


# ── Business hours ───────────────────────────────────────────────

# 2026-11-09 is a Monday, 2026-11-13 a Friday, 2026-11-15 a Sunday.


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        pytest.param(_local(2026, 11, 9, 10), True, id="monday-10am-open"),
        pytest.param(_local(2026, 11, 9, 8, 59), False, id="monday-before-9-closed"),
        pytest.param(_local(2026, 11, 9, 17, 0), False, id="monday-5pm-sharp-closed"),
        pytest.param(_local(2026, 11, 15, 12), False, id="sunday-noon-closed-day"),
    ],
)
async def test_is_open_follows_the_weekly_hours(at: datetime, expected: bool) -> None:
    """Weekday 9-5: open inside, closed before opening, at closing time, and on a day off."""
    assert business_hours.is_open(_business(_WEEKDAY_HOURS), at) is expected


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        pytest.param(_local(2026, 11, 13, 23), True, id="friday-11pm-open"),
        pytest.param(_local(2026, 11, 14, 1, 30), True, id="saturday-1-30am-still-friday-shift"),
        pytest.param(_local(2026, 11, 14, 2, 30), False, id="saturday-2-30am-closed"),
    ],
)
async def test_hours_that_run_past_midnight(at: datetime, expected: bool) -> None:
    """Friday 18:00-02:00: open late Friday and until 2am Saturday, closed after."""
    business = _business({"friday": {"open": "18:00", "close": "02:00"}})
    assert business_hours.is_open(business, at) is expected


async def test_hours_are_read_in_the_businesss_own_timezone() -> None:
    """9:30am in New York is open for a New York business, while a Seattle business (6:30am) is closed."""
    at = datetime(2026, 11, 9, 9, 30, tzinfo=ZoneInfo("America/New_York"))
    assert business_hours.is_open(_business(_WEEKDAY_HOURS, "America/New_York"), at) is True
    assert business_hours.is_open(_business(_WEEKDAY_HOURS), at) is False


@pytest.mark.parametrize(
    ("hours", "timezone"),
    [
        pytest.param(None, "America/Los_Angeles", id="no-hours"),
        pytest.param(
            {"Mon–Sat": {"open": "10:00 AM", "close": "7:00 PM"}},
            "America/Los_Angeles",
            id="free-form-label",
        ),
        pytest.param(
            {"monday": {"open": "9am", "close": "5pm"}}, "America/Los_Angeles", id="unreadable-time"
        ),
        pytest.param(_WEEKDAY_HOURS, "Not/AZone", id="unknown-timezone"),
    ],
)
async def test_unreadable_hours_count_as_open(hours: dict | None, timezone: str) -> None:
    """Fail open: with hours we can't read, a Sunday 3am alert goes out now rather than being held."""
    business = _business(hours, timezone)
    at = _local(2026, 11, 15, 3)
    assert business_hours.is_open(business, at) is True
    assert business_hours.next_opening(business, at) == at.astimezone(UTC)


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        pytest.param(
            _local(2026, 11, 13, 18), _local(2026, 11, 16, 9), id="friday-evening-to-monday-9am"
        ),
        pytest.param(
            _local(2026, 11, 9, 7), _local(2026, 11, 9, 9), id="monday-early-to-same-day-9am"
        ),
        pytest.param(_local(2026, 11, 9, 11), _local(2026, 11, 9, 11), id="already-open-is-now"),
    ],
)
async def test_next_opening(at: datetime, expected: datetime) -> None:
    """The held texts go out at the next opening: Monday 9am after a Friday evening, now if already open."""
    assert business_hours.next_opening(_business(_WEEKDAY_HOURS), at) == expected.astimezone(UTC)


# ── Shared setup for claims and jobs ─────────────────────────────


class _Sends:
    """Stub every alert send and record it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.texts: list[tuple[str, str]] = []  # (to, body)
        self.emails: list[tuple[list[str], str]] = []  # (to, text)

        async def _sms(db, to: str, body: str, media_url: str | None = None) -> SmsResult:  # noqa: ANN001
            self.texts.append((to, body))
            return SmsResult(ok=True, status="sent", sid=f"SM_{len(self.texts)}")

        async def _email(to: list[str], subject: str, text: str) -> EmailResult:
            self.emails.append((to, text))
            return EmailResult(status="sent", id="em")

        monkeypatch.setattr("app.services.owner_notifications.send_sms", _sms)
        monkeypatch.setattr("app.services.owner_notifications.send_email", _email)

    def bodies_to(self, phone: str) -> list[str]:
        return [body for to, body in self.texts if to == phone]


_TOM, _SARA, _PENDING = "+12065550002", "+12065550003", "+12065550004"


async def _team(db: AsyncSession, hours: dict | None = None) -> tuple[Business, Conversation]:
    """A business with Tom and Sara (both said YES), Pat (hasn't), an owner login, and Jane's conversation."""
    business = _business(hours)
    jane = Customer(business_id=business.id, name="Jane Doe", phone="+12065550100")
    db.add_all([business, jane])
    await db.flush()
    conv = Conversation(
        business_id=business.id, channel="phone", status="open", customer_id=jane.id
    )
    db.add_all(
        [
            conv,
            AlertRecipient(
                business_id=business.id, position=0, name="Tom", phone=_TOM, sms_consent="granted"
            ),
            AlertRecipient(
                business_id=business.id, position=1, name="Sara", phone=_SARA, sms_consent="granted"
            ),
            AlertRecipient(
                business_id=business.id,
                position=2,
                name="Pat",
                phone=_PENDING,
                sms_consent="pending",
            ),
            User(business_id=business.id, email="owner@x.test", role="owner"),
        ]
    )
    await db.commit()
    return business, conv


def _token_in(body: str) -> str:
    """The claim token at the end of an alert text ("... Take it: https://.../c/<token>")."""
    return body.rsplit("/c/", 1)[1]


async def _escalate(
    db: AsyncSession, business: Business, conv: Conversation, trigger: str = "customer_requested"
) -> None:
    await open_escalation(
        db, business, conv, trigger=trigger, reason="billing question", customer_name="Jane Doe"
    )
    await db.commit()


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)


# ── Claim links ──────────────────────────────────────────────────


async def test_each_person_gets_their_own_link_and_only_its_hash_is_stored(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tom and Sara get different links; the database holds hashes, never the tokens; Pat (no YES) gets none."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)

    await _escalate(db, business, conv)

    tom_token, sara_token = (
        _token_in(sends.bodies_to(_TOM)[0]),
        _token_in(sends.bodies_to(_SARA)[0]),
    )
    assert tom_token != sara_token and len(tom_token) >= 40
    links = (await db.scalars(select(EscalationClaimLink))).all()
    assert sorted(link.recipient_name for link in links) == ["Sara", "Tom"]
    assert {tom_token, sara_token}.isdisjoint({link.token_hash for link in links})
    assert sends.bodies_to(_PENDING) == []


async def test_claim_page_shows_the_open_escalation(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening Tom's link: who it's for, Jane's name and number, the reason, and the last 6 messages oldest first."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    for n in range(8):
        db.add(
            Message(
                conversation_id=conv.id,
                direction="in",
                sender_type="customer",
                body=f"message {n}",
                created_at=datetime(2026, 11, 8, 10, n, tzinfo=UTC),
            )
        )
    await db.commit()
    await _escalate(db, business, conv, trigger="emergency")

    body = (await client.get(f"/api/v1/claims/{_token_in(sends.bodies_to(_TOM)[0])}")).json()

    assert (body["status"], body["you"], body["business_name"]) == ("open", "Tom", "Test HVAC")
    assert (body["customer_name"], body["customer_phone"]) == ("Jane Doe", "+12065550100")
    assert (body["reason"], body["emergency"], body["channel"]) == (
        "billing question",
        True,
        "phone",
    )
    assert [m["body"] for m in body["recent_messages"]] == [f"message {n}" for n in range(2, 8)]
    assert body["inbox_url"].endswith(f"/inbox/{conv.id}")


async def test_an_unknown_link_is_404(client: AsyncClient) -> None:
    """A made-up token looks the same as any wrong guess."""
    response = await client.get("/api/v1/claims/not-a-real-token-at-all")
    assert response.status_code == 404


@pytest.mark.parametrize("how", ["handled", "expired"])
async def test_a_closed_link_shows_no_customer_details(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """After the escalation is handled, or the link is 7 days old, the page says closed and hides Jane's details."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    await _escalate(db, business, conv)
    token = _token_in(sends.bodies_to(_TOM)[0])
    if how == "handled":
        conv.escalation_status, conv.escalation_handled_at = "handled", datetime.now(UTC)
    else:
        for link in (await db.scalars(select(EscalationClaimLink))).all():
            link.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()

    view = (await client.get(f"/api/v1/claims/{token}")).json()
    taken = (await client.post(f"/api/v1/claims/{token}/claim")).json()

    assert view["status"] == "closed"
    assert (view["customer_name"], view["customer_phone"], view["recent_messages"]) == (
        None,
        None,
        [],
    )
    assert taken["result"] == "closed"


# ── Claiming ─────────────────────────────────────────────────────


async def test_first_tap_wins_and_the_others_are_told(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tom claims: the conversation says Tom, Sara gets "Tom is handling Jane Doe", Tom and Pat get no such text."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    await _escalate(db, business, conv)

    response = await client.post(f"/api/v1/claims/{_token_in(sends.bodies_to(_TOM)[0])}/claim")

    body = response.json()
    assert (response.status_code, body["result"], body["status"]) == (200, "claimed", "claimed")
    assert (body["claimed_by"], body["claimed_by_you"]) == ("Tom", True)
    await db.refresh(conv)
    assert conv.escalation_claimed_by == "Tom" and conv.escalation_claimed_at is not None
    assert sends.bodies_to(_SARA)[-1] == "Test HVAC: Tom is handling Jane Doe. No need to call."
    assert len(sends.bodies_to(_TOM)) == 1
    assert sends.bodies_to(_PENDING) == []


async def test_second_person_is_told_who_has_it(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sara taps after Tom: "taken", claimed by Tom, not her; no second round of texts."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    await _escalate(db, business, conv)
    await client.post(f"/api/v1/claims/{_token_in(sends.bodies_to(_TOM)[0])}/claim")
    texts_before = len(sends.texts)

    body = (
        await client.post(f"/api/v1/claims/{_token_in(sends.bodies_to(_SARA)[0])}/claim")
    ).json()

    assert (body["result"], body["claimed_by"], body["claimed_by_you"]) == ("taken", "Tom", False)
    assert len(sends.texts) == texts_before


async def test_tapping_your_own_claim_again_is_fine(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tom taps twice: the second answer is "already_yours" and nobody is texted again."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    await _escalate(db, business, conv)
    url = f"/api/v1/claims/{_token_in(sends.bodies_to(_TOM)[0])}/claim"
    await client.post(url)
    texts_before = len(sends.texts)

    body = (await client.post(url)).json()

    assert body["result"] == "already_yours"
    assert len(sends.texts) == texts_before


async def test_two_people_with_the_same_name_stay_distinct(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two "Mike"s: the second Mike's tap is "taken", not "already_yours", because claims follow the link."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    for person in (await db.scalars(select(AlertRecipient))).all():
        person.name = "Mike"
    await db.commit()
    await _escalate(db, business, conv)
    await client.post(f"/api/v1/claims/{_token_in(sends.bodies_to(_TOM)[0])}/claim")

    body = (
        await client.post(f"/api/v1/claims/{_token_in(sends.bodies_to(_SARA)[0])}/claim")
    ).json()

    assert (body["result"], body["claimed_by_you"]) == ("taken", False)


async def test_a_new_escalation_clears_an_old_claim_but_an_emergency_upgrade_keeps_it(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tom's claim survives "now it's an emergency", but once handled, a fresh escalation starts unclaimed."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    await _escalate(db, business, conv)
    await client.post(f"/api/v1/claims/{_token_in(sends.bodies_to(_TOM)[0])}/claim")

    await _escalate(db, business, conv, trigger="emergency")
    assert conv.escalation_claimed_by == "Tom"

    conv.escalation_status, conv.escalation_handled_at = "handled", datetime.now(UTC)
    await _escalate(db, business, conv)
    assert (conv.escalation_claimed_by, conv.escalation_claimed_via) == (None, None)


# ── Scheduling in open_escalation ────────────────────────────────


async def _tasks(db: AsyncSession) -> list[ScheduledTask]:
    db.expire_all()
    return list((await db.scalars(select(ScheduledTask).order_by(ScheduledTask.run_at))).all())


async def test_in_hours_the_team_is_texted_now_and_a_realert_is_scheduled(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """During business hours: texts go out now and one re-alert is scheduled 10 minutes later."""
    sends = _Sends(monkeypatch)
    monkeypatch.setattr(business_hours, "is_open", lambda *_: True)
    business, conv = await _team(db, _WEEKDAY_HOURS)
    business_id, conv_id = business.id, conv.id
    before = datetime.now(UTC)

    await _escalate(db, business, conv)

    assert {to for to, _ in sends.texts} == {_TOM, _SARA}
    [task] = await _tasks(db)
    assert (task.kind, task.payload, task.business_id) == (
        REALERT_KIND,
        {"conversation_id": str(conv_id)},
        business_id,
    )
    run_at = task.run_at.replace(tzinfo=UTC) if task.run_at.tzinfo is None else task.run_at
    assert before + REALERT_AFTER <= run_at <= datetime.now(UTC) + REALERT_AFTER


async def test_after_hours_a_callback_request_is_emailed_now_and_texted_at_opening(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sunday night billing question: no texts now; the owner login gets the email; a held-text job waits for Monday 9am."""
    sends = _Sends(monkeypatch)
    opening = _local(2026, 11, 16, 9).astimezone(UTC)
    monkeypatch.setattr(business_hours, "is_open", lambda *_: False)
    monkeypatch.setattr(business_hours, "next_opening", lambda *_: opening)
    business, conv = await _team(db, _WEEKDAY_HOURS)

    await _escalate(db, business, conv)

    assert sends.texts == []
    assert [to for to, _ in sends.emails] == [["owner@x.test"]]
    assert "Take it: " in sends.emails[0][1]
    [task] = await _tasks(db)
    assert task.kind == HELD_ALERT_KIND
    assert task.payload["body"] == "Test HVAC: Jane Doe needs a callback - billing question."
    assert task.run_at.replace(tzinfo=UTC) == opening


async def test_after_hours_an_emergency_is_texted_right_away(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Emergencies never wait: texts now and a normal re-alert, even when the business is closed."""
    sends = _Sends(monkeypatch)
    monkeypatch.setattr(business_hours, "is_open", lambda *_: False)
    business, conv = await _team(db, _WEEKDAY_HOURS)

    await _escalate(db, business, conv, trigger="emergency")

    assert {to for to, _ in sends.texts} == {_TOM, _SARA}
    assert [t.kind for t in await _tasks(db)] == [REALERT_KIND]


async def test_a_repeat_caller_schedules_no_new_job(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jane's second call joins her open escalation; the first one's re-alert covers both."""
    _Sends(monkeypatch)
    monkeypatch.setattr(business_hours, "is_open", lambda *_: True)
    business, conv = await _team(db)
    await _escalate(db, business, conv)
    second = Conversation(
        business_id=business.id, channel="chat", status="open", customer_id=conv.customer_id
    )
    db.add(second)
    await db.commit()

    await _escalate(db, business, second)

    assert len(await _tasks(db)) == 1


# ── The scheduled jobs ───────────────────────────────────────────


@pytest.fixture
def jobs_on_test_db(engine, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    """Point the job handlers' own sessions at the test database."""
    monkeypatch.setattr(
        escalation_jobs, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )


def _task(conv: Conversation, business: Business, **payload) -> DueTask:
    return DueTask(
        uuid.uuid4(), business.id, datetime.now(UTC), {"conversation_id": str(conv.id), **payload}
    )


@pytest.mark.usefixtures("jobs_on_test_db")
async def test_realert_texts_everyone_again_when_still_unclaimed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """10 minutes on, nobody took it: Tom and Sara get "Still waiting" with fresh claim links."""
    sends = _Sends(monkeypatch)
    monkeypatch.setattr(business_hours, "is_open", lambda *_: True)
    business, conv = await _team(db)
    await _escalate(db, business, conv)
    sent_before = len(sends.texts)

    outcome = await escalation_jobs.send_realert(_task(conv, business))

    assert outcome.status == "done"
    again = sends.texts[sent_before:]
    assert {to for to, _ in again} == {_TOM, _SARA}
    assert again[0][1].startswith(
        "Test HVAC: Still waiting - nobody has taken Jane Doe's request yet - billing question. Take it: "
    )


@pytest.mark.parametrize("state", ["claimed", "handled", "realerted-recently", "missing"])
@pytest.mark.usefixtures("jobs_on_test_db")
async def test_realert_is_skipped_when_it_is_no_longer_needed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Already claimed, handled, re-alerted in the last 10 minutes, or gone: no texts, outcome "skipped"."""
    sends = _Sends(monkeypatch)
    monkeypatch.setattr(business_hours, "is_open", lambda *_: True)
    business, conv = await _team(db)
    await _escalate(db, business, conv)
    task = _task(conv, business)
    if state == "claimed":
        conv.escalation_claimed_by = "Tom"
    elif state == "handled":
        conv.escalation_status, conv.escalation_handled_at = "handled", datetime.now(UTC)
    elif state == "realerted-recently":
        conv.state_json = {escalation_jobs.REALERTED_AT_KEY: datetime.now(UTC).isoformat()}
    else:
        task = DueTask(
            uuid.uuid4(), business.id, datetime.now(UTC), {"conversation_id": str(uuid.uuid4())}
        )
    await db.commit()
    sent_before = len(sends.texts)

    outcome = await escalation_jobs.send_realert(task)

    assert outcome.status == "skipped"
    assert len(sends.texts) == sent_before


@pytest.mark.usefixtures("jobs_on_test_db")
async def test_held_texts_go_out_at_opening_and_schedule_a_realert(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Monday 9am, still open: Tom and Sara are texted the held alert (texts only) and a re-alert is scheduled."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    conv.escalation_status, conv.escalation_trigger = "needs_review", "customer_requested"
    conv.escalation_reason = "billing question"
    db.add(
        AlertRecipient(
            business_id=business.id,
            position=3,
            name="Ann",
            email="ann@x.test",
            sms_enabled=False,
            email_enabled=True,
            sms_consent="pending",
        )
    )
    await db.commit()

    outcome = await escalation_jobs.send_held_alert(
        _task(conv, business, body="Test HVAC: Jane Doe needs a callback - billing question.")
    )

    assert outcome.status == "done"
    assert {to for to, _ in sends.texts} == {_TOM, _SARA}
    assert sends.emails == []
    assert [t.kind for t in await _tasks(db)] == [REALERT_KIND]


@pytest.mark.usefixtures("jobs_on_test_db")
async def test_held_texts_are_skipped_once_someone_has_claimed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner claimed it from the email overnight: no texts at opening, no re-alert."""
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    conv.escalation_status, conv.escalation_claimed_by = "needs_review", "Owner"
    await db.commit()

    outcome = await escalation_jobs.send_held_alert(_task(conv, business, body="x"))

    assert outcome.status == "skipped"
    assert sends.texts == []
    assert await _tasks(db) == []


async def test_messages_saved_at_the_same_moment_keep_their_order(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a phone transcript is saved in one transaction, so messages share a timestamp.

    The customer's message (saved first) must still come before the AI's reply.
    """
    sends = _Sends(monkeypatch)
    business, conv = await _team(db)
    same_moment = datetime(2026, 11, 8, 10, 0, tzinfo=UTC)
    db.add(
        Message(
            conversation_id=conv.id,
            direction="in",
            sender_type="customer",
            body="Water everywhere!",
            created_at=same_moment,
        )
    )
    db.add(
        Message(
            conversation_id=conv.id,
            direction="out",
            sender_type="ai",
            body="Turn off the main valve.",
            created_at=same_moment,
        )
    )
    await db.commit()
    await _escalate(db, business, conv)

    body = (await client.get(f"/api/v1/claims/{_token_in(sends.bodies_to(_TOM)[0])}")).json()

    assert [m["sender_type"] for m in body["recent_messages"]] == ["customer", "ai"]
