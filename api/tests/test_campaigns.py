"""Email campaigns (Contacts M6): who gets them, the footer, the send window, the
weekly limit, batches, the spam-complaint pause, and the owner-only API.

Resend and the LLM are stubbed; nothing is sent.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents import campaign_copy
from app.agents.campaign_copy import CampaignCopy
from app.core.auth import AuthUser, get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import (
    Business,
    Campaign,
    CampaignRecipient,
    Conversation,
    Customer,
    EmailUnsubscribe,
    Lead,
    ScheduledTask,
)
from app.services import campaigns as campaigns_mod
from app.services import customer_email, scheduler
from app.services.campaigns import (
    CAMPAIGN_BATCH_KIND,
    CAMPAIGNS_PAUSED_KEY,
    MAILING_ADDRESS_KEY,
    CampaignError,
    CampaignFilters,
    compose_email,
    create_campaign,
    next_send_time,
    record_campaign_event,
    select_recipients,
    send_batch,
)
from app.services.scheduler import DueTask

pytestmark = pytest.mark.asyncio

BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")  # the dev user's business
OWNER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
# Noon on a Monday in Seattle (business hours), as UTC.
NOON_PACIFIC = datetime(2026, 11, 16, 20, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def email_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "customer_email_domain", "mail.business.example")
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    monkeypatch.setattr(settings, "email_link_secret", "link-secret")
    monkeypatch.setattr(settings, "webhook_url", "https://api.example.test")
    monkeypatch.setattr(settings, "resend_events_webhook_secret", None)


@pytest.fixture
def resend(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Stub Resend; returns the list of payloads "sent"."""
    sent: list[dict[str, Any]] = []

    class _Response:
        status_code = 200
        text = "{}"

        def json(self) -> dict[str, str]:
            return {"id": f"re_{len(sent)}"}

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        async def post(self, _url: str, json: dict[str, Any], headers: dict[str, str]) -> _Response:  # noqa: A002
            sent.append(json)
            return _Response()

    monkeypatch.setattr(customer_email.httpx, "AsyncClient", _Client)
    return sent


@pytest_asyncio.fixture
async def business(db: AsyncSession) -> Business:
    biz = Business(
        id=BUSINESS_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={MAILING_ADDRESS_KEY: "PO Box 12, Bellevue, WA 98004"},
    )
    db.add(biz)
    await db.flush()
    return biz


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
        app.dependency_overrides.pop(get_current_user, None)


async def _contact(
    db: AsyncSession, name: str | None, email: str | None, **fields: Any
) -> Customer:
    customer = Customer(business_id=BUSINESS_ID, name=name, email=email, **fields)
    db.add(customer)
    await db.flush()
    return customer


# ── Who gets it ──────────────────────────────────────────────────


async def test_recipients_leave_out_the_right_people(db: AsyncSession, business: Business) -> None:
    """From five contacts, only one is emailed: the rest have no email, unsubscribed,
    got a campaign this week, or are hidden as spam; a shared email is sent once."""
    await _contact(db, "Ana Lopez", "Ana@example.com")
    await _contact(db, "Ana L", "ana@example.com")  # same address: once
    await _contact(db, "No Email", None)
    await _contact(db, "Gone", "gone@example.com")
    db.add(EmailUnsubscribe(business_id=BUSINESS_ID, email="gone@example.com", reason="link"))
    await _contact(db, "Recent", "recent@example.com")
    old = Campaign(
        business_id=BUSINESS_ID,
        created_by_user_id=OWNER_ID,
        created_by_email="o@x.com",
        subject="s",
        body="b",
    )
    db.add(old)
    await db.flush()
    db.add(
        CampaignRecipient(
            campaign_id=old.id,
            business_id=BUSINESS_ID,
            email="recent@example.com",
            status="sent",
            sent_at=NOON_PACIFIC - timedelta(days=2),
        )
    )
    spammer = await _contact(db, None, "spam@example.com")
    db.add(
        Conversation(
            business_id=BUSINESS_ID,
            customer_id=spammer.id,
            channel="phone",
            status="closed",
            caller_type="spam",
        )
    )
    await db.flush()

    selection = await select_recipients(db, BUSINESS_ID, CampaignFilters(), NOON_PACIFIC)
    assert [(email, first) for _, email, first in selection.recipients] == [
        ("ana@example.com", "Ana")
    ]
    assert (selection.no_email, selection.unsubscribed, selection.recently_emailed) == (1, 1, 1)


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        pytest.param(
            CampaignFilters(customers_only=True), ["past@example.com"], id="customers-only"
        ),
        pytest.param(
            CampaignFilters(stage="lost", lost_reason="price"),
            ["price@example.com"],
            id="lost-on-price",
        ),
        pytest.param(CampaignFilters(source="import"), ["past@example.com"], id="imported-only"),
        pytest.param(
            CampaignFilters(customers_only=True, no_job_in_days=180),
            [],
            id="customers-not-seen-in-6-months",
        ),
    ],
)
async def test_filters(
    db: AsyncSession, business: Business, filters: CampaignFilters, expected: list[str]
) -> None:
    """Table: campaign filters and the addresses they reach."""
    await _contact(
        db,
        "Past",
        "past@example.com",
        source="import",
        is_past_customer=True,
        last_service_at=NOON_PACIFIC - timedelta(days=30),
    )
    lost = await _contact(db, "Price", "price@example.com")
    db.add(Lead(business_id=BUSINESS_ID, customer_id=lost.id, stage="lost", lost_reason="price"))
    await db.flush()
    selection = await select_recipients(db, BUSINESS_ID, filters, NOON_PACIFIC)
    assert sorted(email for _, email, _ in selection.recipients) == expected


# ── The email itself ─────────────────────────────────────────────


async def test_email_has_greeting_and_legal_footer(business: Business) -> None:
    """Every campaign email greets by first name and ends with the promo notice,
    the mailing address and a one-click unsubscribe link."""
    text = compose_email(
        business, "It's tune-up season.", "Ana", "PO Box 12, Bellevue, WA", "https://u/x"
    )
    assert text.startswith("Hi Ana,\n\nIt's tune-up season.\n\nMike's HVAC")
    assert "This is a promotional email from Mike's HVAC" in text
    assert "Mike's HVAC · PO Box 12, Bellevue, WA" in text
    assert text.rstrip().endswith("Unsubscribe (one click, no login): https://u/x")


@pytest.mark.parametrize(
    ("utc_now", "expected"),
    [
        pytest.param(
            datetime(2026, 11, 16, 20, 0, tzinfo=UTC),
            datetime(2026, 11, 16, 20, 0, tzinfo=UTC),
            id="noon-sends-now",
        ),
        pytest.param(
            datetime(2026, 11, 16, 15, 0, tzinfo=UTC),
            datetime(2026, 11, 16, 17, 0, tzinfo=UTC),
            id="7am-waits-for-9am",
        ),
        pytest.param(
            datetime(2026, 11, 17, 5, 0, tzinfo=UTC),
            datetime(2026, 11, 17, 17, 0, tzinfo=UTC),
            id="9pm-waits-for-tomorrow-9am",
        ),
    ],
)
async def test_send_window(business: Business, utc_now: datetime, expected: datetime) -> None:
    """Table: the time (Seattle business) and when sending may start: 9am-8pm local only."""
    assert next_send_time(business, utc_now) == expected


# ── Creating and sending ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        pytest.param("no_email_setup", "isn't set up", id="email-not-set-up"),
        pytest.param("no_address", "mailing address", id="no-mailing-address"),
        pytest.param("paused", "paused", id="campaigns-paused"),
        pytest.param("nobody", "Nobody to send to", id="no-recipients"),
    ],
)
async def test_campaign_refusals(
    db: AsyncSession, business: Business, monkeypatch: pytest.MonkeyPatch, setup: str, message: str
) -> None:
    """Table: what blocks a campaign, and words the owner sees."""
    if setup != "nobody":
        await _contact(db, "Ana", "ana@example.com")
    if setup == "no_email_setup":
        monkeypatch.setattr(settings, "customer_email_domain", None)
    if setup == "no_address":
        business.settings_json = {}
    if setup == "paused":
        business.settings_json = {
            **business.settings_json,
            CAMPAIGNS_PAUSED_KEY: {"reason": "Too many complaints"},
        }
    with pytest.raises(CampaignError, match=message):
        await create_campaign(
            db,
            business,
            user_id=OWNER_ID,
            user_email="o@x.com",
            subject="Hi",
            body="Body",
            filters=CampaignFilters(),
            now=NOON_PACIFIC,
        )


@pytest.fixture
def job_db(engine, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(campaigns_mod, "AsyncSessionLocal", factory)
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", factory)


@pytest.fixture
def frozen_noon(monkeypatch: pytest.MonkeyPatch) -> None:
    """The batch sender runs at noon Seattle time."""

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            return NOON_PACIFIC if tz is None else NOON_PACIFIC.astimezone(tz)

    monkeypatch.setattr(campaigns_mod, "datetime", _Clock)


async def _start(db: AsyncSession, business: Business, *emails: str) -> Campaign:
    for email in emails:
        await _contact(db, email.split("@")[0].title(), email)
    campaign = await create_campaign(
        db,
        business,
        user_id=OWNER_ID,
        user_email="o@x.com",
        subject="Tune-up time",
        body="It's tune-up season.",
        filters=CampaignFilters(),
        now=NOON_PACIFIC,
    )
    await db.commit()
    return campaign


def _task(campaign: Campaign) -> DueTask:
    return DueTask(
        id=uuid.uuid4(),
        business_id=BUSINESS_ID,
        run_at=NOON_PACIFIC,
        payload={"campaign_id": str(campaign.id)},
    )


async def test_campaign_sends_and_finishes(
    db: AsyncSession,
    business: Business,
    resend: list[dict[str, Any]],
    job_db: None,
    frozen_noon: None,
) -> None:
    """Creating snapshots the recipients and books a batch; the batch emails each one
    with the footer and unsubscribe header, and the campaign finishes as sent."""
    campaign = await _start(db, business, "ana@example.com", "tom@example.com")
    task = (
        await db.execute(select(ScheduledTask).where(ScheduledTask.kind == CAMPAIGN_BATCH_KIND))
    ).scalar_one()
    assert task.payload == {"campaign_id": str(campaign.id)}

    outcome = await send_batch(_task(campaign))
    assert outcome.status == "done"
    assert sorted(payload["to"][0] for payload in resend) == ["ana@example.com", "tom@example.com"]
    assert "List-Unsubscribe" in resend[0]["headers"]
    assert "PO Box 12, Bellevue, WA 98004" in resend[0]["text"]
    await db.refresh(campaign)
    assert (campaign.status, campaign.sent_count) == ("sent", 2)


async def test_someone_who_unsubscribes_mid_campaign_is_skipped(
    db: AsyncSession,
    business: Business,
    resend: list[dict[str, Any]],
    job_db: None,
    frozen_noon: None,
) -> None:
    """An address that unsubscribed after the campaign was created isn't emailed."""
    campaign = await _start(db, business, "ana@example.com", "tom@example.com")
    db.add(EmailUnsubscribe(business_id=BUSINESS_ID, email="tom@example.com", reason="link"))
    await db.commit()
    await send_batch(_task(campaign))
    assert [payload["to"][0] for payload in resend] == ["ana@example.com"]
    tom = (
        await db.execute(
            select(CampaignRecipient).where(CampaignRecipient.email == "tom@example.com")
        )
    ).scalar_one()
    assert (tom.status, tom.skip_reason) == ("skipped", "unsubscribed")


async def test_big_campaigns_go_in_batches(
    db: AsyncSession,
    business: Business,
    resend: list[dict[str, Any]],
    job_db: None,
    frozen_noon: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With more recipients than a batch holds, the rest are booked for the next run."""
    monkeypatch.setattr(campaigns_mod, "BATCH_SIZE", 1)
    campaign = await _start(db, business, "ana@example.com", "tom@example.com")
    await send_batch(_task(campaign))
    assert len(resend) == 1
    await db.refresh(campaign)
    assert campaign.status == "sending"
    pending_tasks = (
        (
            await db.execute(
                select(ScheduledTask).where(
                    ScheduledTask.kind == CAMPAIGN_BATCH_KIND, ScheduledTask.status == "pending"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(pending_tasks) == 2  # the first booking (unclaimed in this test) and the next batch


async def test_outside_business_hours_the_batch_waits(
    db: AsyncSession,
    business: Business,
    resend: list[dict[str, Any]],
    job_db: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At 9pm in Seattle nothing is sent; the batch moves to 9am."""
    campaign = await _start(db, business, "ana@example.com")
    nine_pm = datetime(2026, 11, 17, 5, 0, tzinfo=UTC)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            return nine_pm if tz is None else nine_pm.astimezone(tz)

    monkeypatch.setattr(campaigns_mod, "datetime", _Clock)
    outcome = await send_batch(_task(campaign))
    assert outcome.status == "skipped" and resend == []


# ── Spam complaints ──────────────────────────────────────────────


async def test_complaints_over_the_limit_pause_campaigns(
    db: AsyncSession, business: Business
) -> None:
    """One complaint on a 100-email campaign (1%, over Gmail's 0.3%) pauses the
    business's campaigns, including this one; a bounce only counts."""
    campaign = Campaign(
        business_id=BUSINESS_ID,
        created_by_user_id=OWNER_ID,
        created_by_email="o@x.com",
        subject="Offer",
        body="b",
        status="sending",
        sent_count=100,
    )
    db.add(campaign)
    await db.flush()
    await record_campaign_event(db, business, campaign.id, "bounce")
    assert (campaign.bounce_count, business.settings_json.get(CAMPAIGNS_PAUSED_KEY)) == (1, None)

    await record_campaign_event(db, business, campaign.id, "complaint")
    await db.refresh(campaign)
    assert campaign.status == "paused"
    assert 'marked "Offer" as spam' in business.settings_json[CAMPAIGNS_PAUSED_KEY]["reason"]


# ── API ──────────────────────────────────────────────────────────


async def test_owner_flow(
    client: AsyncClient, db: AsyncSession, business: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preview counts, AI draft, create, pause, resume, list: the owner's path."""
    await _contact(db, "Ana", "ana@example.com")

    async def _draft(_business: Business, goal: str) -> CampaignCopy:
        return CampaignCopy(subject="Furnace tune-up season", body=f"About: {goal}")

    monkeypatch.setattr("app.api.v1.campaigns.draft_campaign_copy", _draft)
    assert (await client.post("/api/v1/campaigns/preview", json={})).json()["will_send"] == 1
    draft = (await client.post("/api/v1/campaigns/draft", json={"goal": "tune-up reminder"})).json()
    assert draft["subject"] == "Furnace tune-up season"

    created = await client.post(
        "/api/v1/campaigns", json={"subject": draft["subject"], "body": draft["body"]}
    )
    assert created.status_code == 201
    campaign_id = created.json()["id"]
    assert (await client.post(f"/api/v1/campaigns/{campaign_id}/pause")).json()[
        "status"
    ] == "paused"
    assert (await client.post(f"/api/v1/campaigns/{campaign_id}/resume")).json()[
        "status"
    ] == "sending"
    assert [c["id"] for c in (await client.get("/api/v1/campaigns")).json()] == [campaign_id]


async def test_create_explains_why_it_cant_send(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Without a mailing address the owner gets 409 and a plain reason."""
    await _contact(db, "Ana", "ana@example.com")
    business.settings_json = {}
    resp = await client.post("/api/v1/campaigns", json={"subject": "S", "body": "B"})
    assert resp.status_code == 409
    assert "mailing address" in resp.json()["detail"]


async def test_mailing_address_setting(client: AsyncClient, business: Business) -> None:
    """The owner saves the footer's mailing address; settings say whether email is ready."""
    resp = await client.put(
        "/api/v1/campaigns/settings", json={"mailing_address": "  123 Main St, Bellevue, WA 98004 "}
    )
    assert resp.json() == {
        "email_ready": True,
        "mailing_address": "123 Main St, Bellevue, WA 98004",
        "paused_reason": None,
    }


@pytest.mark.parametrize(
    "path", ["/api/v1/campaigns", "/api/v1/campaigns/settings"], ids=["list", "settings"]
)
async def test_campaigns_are_owner_only(client: AsyncClient, business: Business, path: str) -> None:
    """Staff can't see or send campaigns (403)."""
    staff = AuthUser(id=uuid.uuid4(), email="s@example.com", business_id=BUSINESS_ID, role="staff")
    app.dependency_overrides[get_current_user] = lambda: staff
    assert (await client.get(path)).status_code == 403


async def test_another_business_cannot_see_my_campaign(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """A campaign id from another business answers 404."""
    campaign = Campaign(
        business_id=BUSINESS_ID,
        created_by_user_id=OWNER_ID,
        created_by_email="o@x.com",
        subject="s",
        body="b",
    )
    db.add(campaign)
    await db.flush()
    other = AuthUser(id=uuid.uuid4(), email="x@example.com", business_id=uuid.uuid4(), role="owner")
    app.dependency_overrides[get_current_user] = lambda: other
    assert (await client.get(f"/api/v1/campaigns/{campaign.id}")).status_code == 404


async def test_draft_failure_is_explained(
    client: AsyncClient, business: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the AI can't draft, the owner gets 502 with a plain message."""

    def _broken(**_kwargs: Any) -> None:
        raise RuntimeError("model down")

    monkeypatch.setattr(campaign_copy, "_build_llm", _broken)
    resp = await client.post("/api/v1/campaigns/draft", json={"goal": "tune-ups"})
    assert resp.status_code == 502
    assert json.loads(resp.text)["detail"].startswith("The AI couldn't draft it")
