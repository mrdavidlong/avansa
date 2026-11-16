"""Endpoint tests for /api/v1/contacts (docs/plans/contacts-and-campaigns.md, M1).

Runs against in-memory SQLite with the dev-fallback auth user (an owner of
business 2222...), overridden per test where a staff user or another
business's user is needed.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.tools.lead_tools import link_conversation_to_caller
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import (
    Booking,
    Business,
    ContactEdit,
    Conversation,
    Customer,
    Followup,
    Lead,
    Message,
    ServiceCatalogItem,
    SmsOptOut,
)

pytestmark = pytest.mark.asyncio

BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")  # the dev user's business
OTHER_BUSINESS_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
# A fixed "now" so booking-time rules don't depend on when the suite runs.
NOW = datetime(2026, 11, 16, 18, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def businesses(db: AsyncSession) -> tuple[Business, Business]:
    mine = Business(
        id=BUSINESS_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    other = Business(
        id=OTHER_BUSINESS_ID,
        name="Other Plumbing",
        timezone="America/Chicago",
        vertical="plumbing",
        plan="standard",
    )
    db.add_all([mine, other])
    await db.flush()
    return mine, other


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


def _sign_in_as(role: str, business_id: uuid.UUID = BUSINESS_ID) -> None:
    """Make requests run as a user with `role` in `business_id`."""
    user = AuthUser(
        id=uuid.uuid4(), email=f"{role}@example.com", business_id=business_id, role=role
    )
    app.dependency_overrides[get_current_user] = lambda: user


async def _contact(
    db: AsyncSession,
    name: str | None,
    phone: str | None = None,
    *,
    business_id: uuid.UUID = BUSINESS_ID,
    email: str | None = None,
    created_at: datetime | None = None,
) -> Customer:
    customer = Customer(business_id=business_id, name=name, phone=phone, email=email)
    if created_at is not None:
        customer.created_at = created_at
    db.add(customer)
    await db.flush()
    return customer


async def _conversation(
    db: AsyncSession, customer: Customer, *, created_at: datetime | None = None, messages: int = 0
) -> Conversation:
    conv = Conversation(
        business_id=customer.business_id, customer_id=customer.id, channel="phone", status="closed"
    )
    if created_at is not None:
        conv.created_at = created_at
    db.add(conv)
    await db.flush()
    for i in range(messages):
        db.add(
            Message(
                conversation_id=conv.id, direction="in", sender_type="customer", body=f"line {i}"
            )
        )
    await db.flush()
    return conv


async def _lead(
    db: AsyncSession,
    customer: Customer,
    stage: str,
    *,
    created_at: datetime,
    service: ServiceCatalogItem | None = None,
) -> Lead:
    lead = Lead(
        business_id=customer.business_id,
        customer_id=customer.id,
        stage=stage,
        service_id=service.id if service else None,
    )
    lead.created_at = created_at
    db.add(lead)
    await db.flush()
    return lead


async def _booking(db: AsyncSession, customer: Customer, status: str, start: datetime) -> Booking:
    booking = Booking(
        business_id=customer.business_id,
        customer_id=customer.id,
        start_time=start,
        end_time=start + timedelta(hours=1),
        status=status,
    )
    db.add(booking)
    await db.flush()
    return booking


# ── List: stages ─────────────────────────────────────────────────


async def test_empty_business_lists_nothing(
    client: AsyncClient, businesses: tuple[Business, Business]
) -> None:
    """A business with no contacts: an empty list and every chip count at zero."""
    resp = await client.get("/api/v1/contacts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["contacts"] == []
    assert body["total"] == 0
    assert body["stage_counts"] == {
        "contacted": 0,
        "lead": 0,
        "booked": 0,
        "quoted": 0,
        "completed": 0,
        "lost": 0,
    }
    assert body["customer_count"] == 0


@pytest.mark.parametrize(
    ("lead_stages", "has_conversation", "expected_stage"),
    [
        pytest.param([], True, "contacted", id="conversation-no-lead-is-contacted"),
        pytest.param(["new"], True, "lead", id="new-lead-is-lead"),
        pytest.param(["qualified"], False, "lead", id="qualified-lead-is-lead"),
        pytest.param(["booked"], True, "booked", id="booked-lead-is-booked"),
        pytest.param(["booked", "new"], True, "lead", id="most-recent-lead-wins"),
        pytest.param([], False, None, id="no-conversation-no-lead-has-no-stage"),
    ],
)
async def test_stage_comes_from_the_most_recent_lead(
    client: AsyncClient,
    db: AsyncSession,
    businesses: tuple[Business, Business],
    lead_stages: list[str],
    has_conversation: bool,
    expected_stage: str | None,
) -> None:
    """Table: a contact's leads (oldest first) and whether they had a conversation,
    and the stage the list shows. The most recent lead decides; Contacted means a
    conversation but never a lead; neither means no stage."""
    customer = await _contact(db, "Sarah Kim", "+14255550101")
    if has_conversation:
        await _conversation(db, customer)
    for offset, stage in enumerate(lead_stages):
        await _lead(db, customer, stage, created_at=NOW - timedelta(days=10 - offset))

    body = (await client.get("/api/v1/contacts")).json()
    assert [row["stage"] for row in body["contacts"]] == [expected_stage]


async def test_completed_booking_gives_the_customer_badge_and_last_job(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """Someone with a completed booking shows the Customer badge, and Last job is
    that booking's start. A cancelled booking alone gives neither."""
    returning = await _contact(db, "Mark Chen", "+14255550102")
    job_start = NOW - timedelta(days=21)
    await _booking(db, returning, "completed", job_start)
    cancelled_only = await _contact(db, "Ana Lopez", "+14255550103")
    await _booking(db, cancelled_only, "cancelled", NOW - timedelta(days=3))

    rows = {row["name"]: row for row in (await client.get("/api/v1/contacts")).json()["contacts"]}
    assert rows["Mark Chen"]["is_customer"] is True
    assert datetime.fromisoformat(rows["Mark Chen"]["last_job_at"]).replace(tzinfo=UTC) == job_start
    assert rows["Ana Lopez"]["is_customer"] is False
    assert rows["Ana Lopez"]["last_job_at"] is None


async def test_stage_filter_keeps_every_chip_count(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """Filtering on Lead returns only the lead, while the chip counts still show
    every stage so the other chips keep their numbers."""
    contacted = await _contact(db, "Question Asker", "+14255550104")
    await _conversation(db, contacted)
    lead_contact = await _contact(db, "Tom Rivera", "+14255550105")
    await _lead(db, lead_contact, "new", created_at=NOW)

    body = (await client.get("/api/v1/contacts", params={"stage": "lead"})).json()
    assert [row["name"] for row in body["contacts"]] == ["Tom Rivera"]
    assert body["total"] == 1
    assert body["stage_counts"] == {
        "contacted": 1,
        "lead": 1,
        "booked": 0,
        "quoted": 0,
        "completed": 0,
        "lost": 0,
    }
    assert body["all_count"] == 2


async def test_customers_only_filter(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """customers_only=true keeps only contacts with the Customer badge."""
    customer = await _contact(db, "Mark Chen", "+14255550102")
    await _booking(db, customer, "completed", NOW - timedelta(days=5))
    await _contact(db, "Not Yet", "+14255550106")

    body = (await client.get("/api/v1/contacts", params={"customers_only": "true"})).json()
    assert [row["name"] for row in body["contacts"]] == ["Mark Chen"]
    assert body["customer_count"] == 1


@pytest.mark.parametrize(
    ("param", "value"),
    [
        pytest.param("stage", "won", id="unknown-stage"),
        pytest.param("sort", "phone", id="unknown-sort"),
    ],
)
async def test_unknown_filter_values_are_rejected(
    client: AsyncClient, businesses: tuple[Business, Business], param: str, value: str
) -> None:
    """An unknown stage or sort answers 422 instead of silently ignoring it."""
    resp = await client.get("/api/v1/contacts", params={param: value})
    assert resp.status_code == 422


# ── List: search and sort ────────────────────────────────────────


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param("sarah", ["Sarah Kim"], id="name-case-insensitive"),
        pytest.param("(425) 555-0101", ["Sarah Kim"], id="phone-with-formatting"),
        pytest.param("TOM@EXAMPLE", ["Tom Rivera"], id="email-case-insensitive"),
        pytest.param("zzz", [], id="no-match"),
    ],
)
async def test_search(
    client: AsyncClient,
    db: AsyncSession,
    businesses: tuple[Business, Business],
    query: str,
    expected: list[str],
) -> None:
    """Table: search text and the contacts it finds, matching name, email or phone digits."""
    await _contact(db, "Sarah Kim", "+14255550101")
    await _contact(db, "Tom Rivera", "+12065550199", email="tom@example.com")

    body = (await client.get("/api/v1/contacts", params={"q": query})).json()
    assert sorted(row["name"] for row in body["contacts"]) == expected


async def test_default_sort_is_most_recent_contact_first_with_never_contacted_last(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """Default order: newest conversation first; a contact with no conversation goes last."""
    old = await _contact(db, "Called Last Month", "+14255550107")
    await _conversation(db, old, created_at=NOW - timedelta(days=30))
    recent = await _contact(db, "Called Today", "+14255550108")
    await _conversation(db, recent, created_at=NOW - timedelta(hours=2))
    await _contact(db, "Never Called", "+14255550109")

    names = [row["name"] for row in (await client.get("/api/v1/contacts")).json()["contacts"]]
    assert names == ["Called Today", "Called Last Month", "Never Called"]


async def test_sort_by_name_and_paging(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """sort=name is A-Z; limit/offset page through it while total counts all."""
    for name in ("Carla", "alice", "Bob"):
        await _contact(db, name)

    body = (
        await client.get("/api/v1/contacts", params={"sort": "name", "limit": 2, "offset": 1})
    ).json()
    assert [row["name"] for row in body["contacts"]] == ["Bob", "Carla"]
    assert body["total"] == 3


# ── Tenant isolation ─────────────────────────────────────────────


async def test_another_business_cannot_see_or_change_my_contacts(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """A user of another business doesn't see my contact in their list, and gets
    404 (not 403, which would confirm it exists) reading, editing or deleting it."""
    mine = await _contact(db, "Sarah Kim", "+14255550101")
    _sign_in_as("owner", OTHER_BUSINESS_ID)

    assert (await client.get("/api/v1/contacts")).json()["contacts"] == []
    assert (await client.get(f"/api/v1/contacts/{mine.id}")).status_code == 404
    assert (
        await client.patch(f"/api/v1/contacts/{mine.id}", json={"name": "Hacked"})
    ).status_code == 404
    assert (await client.delete(f"/api/v1/contacts/{mine.id}")).status_code == 404
    await db.refresh(mine)
    assert mine.name == "Sarah Kim"


# ── Detail ───────────────────────────────────────────────────────


async def test_detail_shows_history(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """The contact page lists their conversations (with how many messages are left
    after the transcript purge), leads with service and summary, and bookings."""
    service = ServiceCatalogItem(business_id=BUSINESS_ID, name="AC repair")
    db.add(service)
    await db.flush()
    customer = await _contact(db, "Sarah Kim", "+14255550101")
    await _conversation(db, customer, messages=3)
    await _conversation(db, customer, created_at=NOW - timedelta(days=30))  # purged: no messages
    lead = await _lead(db, customer, "booked", created_at=NOW, service=service)
    lead.conversation_summary = "AC not cooling; prefers mornings."
    await _booking(db, customer, "scheduled", NOW + timedelta(days=2))

    resp = await client.get(f"/api/v1/contacts/{customer.id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["stage"] == "booked"
    assert body["latest_service"] == "AC repair"
    assert sorted(conv["message_count"] for conv in body["conversations"]) == [0, 3]
    assert body["leads"][0]["service_name"] == "AC repair"
    assert body["leads"][0]["conversation_summary"] == "AC not cooling; prefers mornings."
    assert body["bookings"][0]["status"] == "scheduled"
    assert body["bookings"][0]["business_timezone"] == "America/Los_Angeles"


async def test_unknown_contact_is_404(
    client: AsyncClient, businesses: tuple[Business, Business]
) -> None:
    """A contact id that doesn't exist answers 404."""
    assert (await client.get(f"/api/v1/contacts/{uuid.uuid4()}")).status_code == 404


# ── Edit ─────────────────────────────────────────────────────────


async def test_owner_edit_is_saved_and_recorded(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """Fixing a misheard name and a formatted phone: the phone is stored as E.164,
    the email lowercased, and each change is in the edit history with who did it."""
    customer = await _contact(db, "Sara Kim", "+14255550101")
    _sign_in_as("staff")

    resp = await client.patch(
        f"/api/v1/contacts/{customer.id}",
        json={"name": "Sarah Kim", "phone": "(206) 555-0123", "email": "Sarah@Example.com"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert (body["name"], body["phone"], body["email"]) == (
        "Sarah Kim",
        "+12065550123",
        "sarah@example.com",
    )
    history = {edit["field"]: edit for edit in body["edits"]}
    assert set(history) == {"name", "phone", "email"}
    assert history["name"]["old_value"] == "Sara Kim"
    assert history["phone"]["new_value"] == "+12065550123"
    assert all(
        edit["edited_by"] == "owner" and edit["edited_by_email"] == "staff@example.com"
        for edit in body["edits"]
    )


@pytest.mark.parametrize(
    "bad_phone",
    [pytest.param("555-0123", id="seven-digits"), pytest.param("call me", id="words")],
)
async def test_invalid_phone_changes_nothing(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business], bad_phone: str
) -> None:
    """An unusable phone answers 422 and saves nothing, including other fields in the same edit."""
    customer = await _contact(db, "Sarah Kim", "+14255550101")
    resp = await client.patch(
        f"/api/v1/contacts/{customer.id}", json={"phone": bad_phone, "name": "Changed"}
    )
    assert resp.status_code == 422
    # No refresh: the session shares this object with the request, so a field
    # set before the phone was rejected would show here.
    assert (customer.name, customer.phone) == ("Sarah Kim", "+14255550101")
    assert (await db.execute(select(ContactEdit))).scalars().all() == []


async def test_clearing_and_unchanged_fields(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """null (or blank) clears a field and is recorded; sending a field's current
    value changes nothing and records nothing."""
    customer = await _contact(db, "Sarah Kim", "+14255550101", email="old@example.com")
    resp = await client.patch(
        f"/api/v1/contacts/{customer.id}",
        json={"email": None, "name": "Sarah Kim", "address": "  "},
    )
    assert resp.status_code == 200
    assert resp.json()["email"] is None
    assert [edit["field"] for edit in resp.json()["edits"]] == ["email"]


# ── Delete ───────────────────────────────────────────────────────


async def test_owner_deletes_contact_and_everything_about_them(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """Deleting a contact removes their conversations, leads, past bookings and queued
    follow-ups, but keeps their SMS opt-out so they're never texted again by mistake."""
    customer = await _contact(db, "Sarah Kim", "+14255550101")
    conv = await _conversation(db, customer, messages=2)
    lead = await _lead(db, customer, "booked", created_at=NOW)
    booking = await _booking(db, customer, "completed", NOW - timedelta(days=7))
    db.add(
        Followup(
            business_id=BUSINESS_ID,
            lead_id=lead.id,
            trigger_type="review_request",
            channel="sms",
            due_at=NOW,
        )
    )
    db.add(SmsOptOut(phone="+14255550101", from_number="*"))
    await db.flush()

    resp = await client.delete(f"/api/v1/contacts/{customer.id}")
    assert resp.status_code == 204
    assert await db.get(Customer, customer.id) is None
    assert await db.get(Conversation, conv.id) is None
    assert await db.get(Lead, lead.id) is None
    assert await db.get(Booking, booking.id) is None
    assert (await db.execute(select(Followup))).scalars().all() == []
    assert len((await db.execute(select(SmsOptOut))).scalars().all()) == 1


async def test_upcoming_booking_blocks_delete(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """A contact with a scheduled booking that hasn't started can't be deleted (409),
    so a technician isn't sent to a job that vanished. Nothing is removed."""
    customer = await _contact(db, "Sarah Kim", "+14255550101")
    await _booking(db, customer, "scheduled", datetime.now(UTC) + timedelta(days=1))

    resp = await client.delete(f"/api/v1/contacts/{customer.id}")
    assert resp.status_code == 409
    assert await db.get(Customer, customer.id) is not None


async def test_staff_cannot_delete(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """Deleting a contact is owner-only: staff get 403 and the contact stays."""
    customer = await _contact(db, "Sarah Kim", "+14255550101")
    _sign_in_as("staff")
    assert (await client.delete(f"/api/v1/contacts/{customer.id}")).status_code == 403
    assert await db.get(Customer, customer.id) is not None


# ── Linking calls to contacts ────────────────────────────────────


async def _call(
    db: AsyncSession, *, captured_name: str | None = None, customer_id: uuid.UUID | None = None
) -> Conversation:
    conv = Conversation(
        business_id=BUSINESS_ID,
        channel="phone",
        status="closed",
        captured_name=captured_name,
        customer_id=customer_id,
    )
    db.add(conv)
    await db.flush()
    return conv


async def test_a_call_from_a_new_number_creates_a_contact(
    db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """A caller who only asked a question (no lead) still becomes a contact, keyed on caller ID."""
    conv = await _call(db)
    customer = await link_conversation_to_caller(db, conv, "+1 (425) 555-0110")
    assert customer is not None
    assert customer.phone == "+14255550110"
    assert conv.customer_id == customer.id


async def test_a_call_from_a_known_number_reuses_the_contact(
    db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """A returning caller's number links to the contact already on file, not a new one."""
    existing = await _contact(db, "Sarah Kim", "+14255550101")
    conv = await _call(db)
    assert await link_conversation_to_caller(db, conv, "+14255550101") == existing
    assert len((await db.execute(select(Customer))).scalars().all()) == 1


@pytest.mark.parametrize(
    "caller_number",
    [
        pytest.param(None, id="no-caller-id"),
        pytest.param("anonymous", id="blocked-caller-id"),
        pytest.param("12345", id="too-short"),
    ],
)
async def test_no_usable_caller_id_links_nothing(
    db: AsyncSession, businesses: tuple[Business, Business], caller_number: str | None
) -> None:
    """A blocked, missing or garbled caller ID creates no contact."""
    conv = await _call(db)
    assert await link_conversation_to_caller(db, conv, caller_number) is None
    assert conv.customer_id is None


async def test_a_call_the_tools_already_linked_is_left_alone(
    db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """When create_lead already linked the call (caller gave a different callback
    number), caller ID doesn't relink it."""
    linked = await _contact(db, "Sarah Kim", "+12065550123")
    conv = await _call(db, customer_id=linked.id)
    assert await link_conversation_to_caller(db, conv, "+14255550101") is None
    assert conv.customer_id == linked.id


async def test_end_of_call_webhook_links_the_caller(
    client: AsyncClient, db: AsyncSession, businesses: tuple[Business, Business]
) -> None:
    """End to end: Vapi's end-of-call report for a call from a new number leaves a
    closed conversation linked to a new contact with that number."""
    payload = {
        "message": {
            "type": "end-of-call-report",
            "call": {
                "id": "call_contacts_1",
                "metadata": {"business_id": str(BUSINESS_ID)},
                "customer": {"number": "+14255550111"},
            },
            "artifact": {"messages": [{"role": "user", "content": "Do you service Bellevue?"}]},
        }
    }
    resp = await client.post("/api/v1/vapi/webhook", json=payload)
    assert resp.status_code == 200
    conv = (
        await db.execute(
            select(Conversation).where(Conversation.external_thread_id == "call_contacts_1")
        )
    ).scalar_one()
    customer = await db.get(Customer, conv.customer_id)
    assert customer is not None and customer.phone == "+14255550111"
