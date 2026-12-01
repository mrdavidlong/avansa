"""Lead outcomes (Contacts M3): Booked / Quoted / Completed / Lost taps, and how
they show on Contacts and the Overview."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Booking, Business, Customer, Lead
from app.services.lead_outcomes import set_lead_stage

pytestmark = pytest.mark.asyncio

BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")  # the dev user's business


@pytest_asyncio.fixture
async def business(db: AsyncSession) -> Business:
    biz = Business(
        id=BUSINESS_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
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


async def _customer_with_lead(
    db: AsyncSession, stage: str = "new", *, stage_changed_at: datetime | None = None
) -> tuple[Customer, Lead]:
    customer = Customer(business_id=BUSINESS_ID, name="Sarah Kim", phone="+14255550101")
    db.add(customer)
    await db.flush()
    lead = Lead(
        business_id=BUSINESS_ID,
        customer_id=customer.id,
        stage=stage,
        stage_changed_at=stage_changed_at,
    )
    db.add(lead)
    await db.flush()
    return customer, lead


async def _booking(db: AsyncSession, lead: Lead, status: str, start: datetime) -> Booking:
    booking = Booking(
        business_id=BUSINESS_ID,
        customer_id=lead.customer_id,
        lead_id=lead.id,
        start_time=start,
        end_time=start + timedelta(hours=1),
        status=status,
    )
    db.add(booking)
    await db.flush()
    return booking


# ── Recording an outcome ─────────────────────────────────────────


@pytest.mark.parametrize("stage", ["booked", "quoted", "completed"], ids=lambda s: f"tap-{s}")
async def test_outcome_tap_sets_stage_and_time(
    client: AsyncClient, db: AsyncSession, business: Business, stage: str
) -> None:
    """Tapping Booked, Quoted or Completed saves the stage and when it changed."""
    _, lead = await _customer_with_lead(db)
    resp = await client.patch(f"/api/v1/leads/{lead.id}", json={"stage": stage})
    assert resp.status_code == 200
    body = resp.json()
    assert body["stage"] == stage
    assert body["stage_changed_at"] is not None


async def test_lost_needs_a_reason(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Marking Lost without a reason answers 422 and changes nothing."""
    _, lead = await _customer_with_lead(db, "quoted")
    resp = await client.patch(f"/api/v1/leads/{lead.id}", json={"stage": "lost"})
    assert resp.status_code == 422
    assert lead.stage == "quoted"


async def test_lost_with_reason_and_note_then_won_back(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Lost saves the reason and note; moving it on (they came back) clears both."""
    _, lead = await _customer_with_lead(db, "quoted")
    resp = await client.patch(
        f"/api/v1/leads/{lead.id}",
        json={"stage": "lost", "lost_reason": "price", "lost_note": " Cheaper quote from ABC "},
    )
    assert (resp.json()["lost_reason"], resp.json()["lost_note"]) == (
        "price",
        "Cheaper quote from ABC",
    )

    resp = await client.patch(f"/api/v1/leads/{lead.id}", json={"stage": "booked"})
    assert (resp.json()["stage"], resp.json()["lost_reason"], resp.json()["lost_note"]) == (
        "booked",
        None,
        None,
    )


@pytest.mark.parametrize(
    "from_stage",
    ["lost", "quoted"],
    ids=lambda s: f"reopen-from-{s}",
)
async def test_reopen_as_lead(
    client: AsyncClient, db: AsyncSession, business: Business, from_stage: str
) -> None:
    """Tapping "Reopen as Lead" on a Lost or Quoted request (a mis-tap, or the deal is open
    again) saves stage "new", clears any lost reason, and Contacts shows Lead."""
    _, lead = await _customer_with_lead(db, from_stage)
    if from_stage == "lost":
        lead.lost_reason = "price"
        lead.lost_note = "too expensive"
        await db.flush()
    resp = await client.patch(f"/api/v1/leads/{lead.id}", json={"stage": "new"})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["stage"], body["lost_reason"], body["lost_note"]) == ("new", None, None)
    rows = (await client.get("/api/v1/contacts")).json()["contacts"]
    assert [row["stage"] for row in rows] == ["lead"]


async def test_unknown_lost_reason_is_rejected(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """A lost reason outside the list answers 422."""
    _, lead = await _customer_with_lead(db)
    resp = await client.patch(
        f"/api/v1/leads/{lead.id}", json={"stage": "lost", "lost_reason": "rude"}
    )
    assert resp.status_code == 422


async def test_same_stage_again_keeps_the_original_time(
    db: AsyncSession, business: Business
) -> None:
    """Re-tapping the current stage doesn't restart its clock (a quote stays 3 days old)."""
    three_days_ago = datetime.now(UTC) - timedelta(days=3)
    _, lead = await _customer_with_lead(db, "quoted", stage_changed_at=three_days_ago)
    set_lead_stage(lead, "quoted")
    assert lead.stage_changed_at == three_days_ago


async def test_completed_marks_the_visit_that_happened(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Completing a lead marks its booking that already started as completed; a
    future booking (a separate visit) stays scheduled."""
    _, lead = await _customer_with_lead(db, "booked")
    past = await _booking(db, lead, "scheduled", datetime.now(UTC) - timedelta(days=1))
    future = await _booking(db, lead, "scheduled", datetime.now(UTC) + timedelta(days=7))

    assert (
        await client.patch(f"/api/v1/leads/{lead.id}", json={"stage": "completed"})
    ).status_code == 200
    await db.refresh(past)
    await db.refresh(future)
    assert (past.status, future.status) == ("completed", "scheduled")


async def test_completing_a_booking_completes_its_lead(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Marking a booking completed on the bookings page marks its lead Completed."""
    _, lead = await _customer_with_lead(db, "booked")
    booking = await _booking(db, lead, "scheduled", datetime.now(UTC) - timedelta(hours=3))
    assert (
        await client.patch(f"/api/v1/bookings/{booking.id}", json={"status": "completed"})
    ).status_code == 200
    await db.refresh(lead)
    assert lead.stage == "completed"
    assert lead.stage_changed_at is not None


# ── How it shows on Contacts ─────────────────────────────────────


@pytest.mark.parametrize(
    ("lead_stage", "booking_statuses", "expected"),
    [
        pytest.param("completed", [], "completed", id="completed-tap"),
        pytest.param("booked", ["completed"], "completed", id="completed-booking-wins"),
        pytest.param("booked", ["cancelled"], "lead", id="all-cancelled-is-lead-again"),
        pytest.param("booked", ["no_show"], "lead", id="no-show-is-lead-again"),
        pytest.param("booked", ["cancelled", "scheduled"], "booked", id="rebooked-after-cancel"),
        pytest.param("booked", [], "booked", id="booked-by-tap-no-calendar"),
        pytest.param("quoted", [], "quoted", id="quoted"),
        pytest.param("lost", [], "lost", id="lost"),
    ],
)
async def test_contact_stage_reads_the_lead_and_its_bookings(
    client: AsyncClient,
    db: AsyncSession,
    business: Business,
    lead_stage: str,
    booking_statuses: list[str],
    expected: str,
) -> None:
    """Table: the latest lead's stage and its bookings' statuses, and the stage the
    Contacts list shows. A completed booking means Completed; a booked lead whose
    bookings were all cancelled or no-shows is a Lead again."""
    _, lead = await _customer_with_lead(db, lead_stage)
    for offset, booking_status in enumerate(booking_statuses):
        await _booking(db, lead, booking_status, datetime.now(UTC) - timedelta(days=5 - offset))
    rows = (await client.get("/api/v1/contacts")).json()["contacts"]
    assert [row["stage"] for row in rows] == [expected]


async def test_completed_lead_gives_badge_and_last_job(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """A lead marked Completed (no booking in Avansa) gives the Customer badge, and
    Last job is when it was marked."""
    marked_at = datetime(2026, 11, 1, 17, 0, tzinfo=UTC)
    await _customer_with_lead(db, "completed", stage_changed_at=marked_at)
    row = (await client.get("/api/v1/contacts")).json()["contacts"][0]
    assert row["is_customer"] is True
    assert datetime.fromisoformat(row["last_job_at"]).replace(tzinfo=UTC) == marked_at


async def test_lost_reason_shows_on_the_contact(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """The list carries the latest lead's lost reason, for the row and campaign filters."""
    _, lead = await _customer_with_lead(db, "lost")
    lead.lost_reason = "competitor"
    await db.flush()
    row = (await client.get("/api/v1/contacts")).json()["contacts"][0]
    assert (row["stage"], row["lost_reason"]) == ("lost", "competitor")


@pytest.mark.parametrize(
    ("quoted_ago", "waiting"),
    [
        pytest.param(timedelta(days=3), True, id="quoted-3-days-ago-is-waiting"),
        pytest.param(timedelta(hours=6), False, id="quoted-today-is-not-yet"),
    ],
)
async def test_quotes_waiting_filter(
    client: AsyncClient, db: AsyncSession, business: Business, quoted_ago: timedelta, waiting: bool
) -> None:
    """A quote with no answer for 2+ days is on the follow-up list (and its count);
    a fresh one isn't yet."""
    await _customer_with_lead(db, "quoted", stage_changed_at=datetime.now(UTC) - quoted_ago)
    body = (await client.get("/api/v1/contacts", params={"quote_waiting": "true"})).json()
    assert len(body["contacts"]) == (1 if waiting else 0)
    assert body["quote_waiting_count"] == (1 if waiting else 0)


@pytest.mark.parametrize(
    ("bookings", "listed"),
    [
        pytest.param([("scheduled", -1)], True, id="visit-ended-yesterday-no-outcome"),
        pytest.param([("scheduled", 1)], False, id="visit-is-tomorrow"),
        pytest.param([("completed", -1)], False, id="visit-marked-completed"),
        pytest.param([("cancelled", -1)], False, id="visit-cancelled-so-lead"),
        pytest.param([], False, id="owner-tapped-booked-no-visit-time"),
        pytest.param([("scheduled", -2), ("scheduled", 3)], True, id="one-passed-one-upcoming"),
    ],
)
async def test_past_appointments_filter(
    client: AsyncClient,
    db: AsyncSession,
    business: Business,
    bookings: list[tuple[str, int]],
    listed: bool,
) -> None:
    """Table: a booked lead's bookings as (status, days from now), and whether the
    contact is on the "Past appointments" list (and its count). Only a scheduled
    visit that already ended, with no outcome recorded, counts."""
    _, lead = await _customer_with_lead(db, "booked")
    for booking_status, days in bookings:
        await _booking(db, lead, booking_status, datetime.now(UTC) + timedelta(days=days))
    body = (await client.get("/api/v1/contacts", params={"past_appointment": "true"})).json()
    assert len(body["contacts"]) == (1 if listed else 0)
    assert body["past_appointment_count"] == (1 if listed else 0)


async def _other_customer_with_newer_lead(db: AsyncSession) -> None:
    """A second contact whose lead is newer than everyone else's: the case that
    exposed "latest lead" being read across all customers instead of per contact."""
    other = Customer(business_id=BUSINESS_ID, name="Other Person", phone="+14255550199")
    db.add(other)
    await db.flush()
    db.add(
        Lead(
            business_id=BUSINESS_ID,
            customer_id=other.id,
            stage="new",
            created_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    await db.flush()


@pytest.mark.parametrize(
    ("lead_stage", "booking_statuses", "expected"),
    [
        pytest.param("booked", ["cancelled"], "lead", id="all-cancelled-reads-lead"),
        pytest.param("booked", ["completed"], "completed", id="completed-booking-reads-completed"),
        pytest.param("booked", ["scheduled"], "booked", id="live-booking-reads-booked"),
    ],
)
async def test_stage_uses_each_contacts_own_latest_lead(
    client: AsyncClient,
    db: AsyncSession,
    business: Business,
    lead_stage: str,
    booking_statuses: list[str],
    expected: str,
) -> None:
    """Two contacts, the other one with the newest lead in the business: Sarah's
    stage still comes from her own lead's bookings (cancelled -> Lead,
    completed -> Completed, scheduled -> Booked), not from the other contact's."""
    _, lead = await _customer_with_lead(db, lead_stage)
    for booking_status in booking_statuses:
        await _booking(db, lead, booking_status, datetime.now(UTC) - timedelta(days=2))
    await _other_customer_with_newer_lead(db)
    rows = (await client.get("/api/v1/contacts")).json()["contacts"]
    assert {row["name"]: row["stage"] for row in rows}["Sarah Kim"] == expected


async def test_past_appointments_with_other_contacts(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Two contacts, the other one with the newest lead: Sarah's visit that ended
    yesterday with no outcome is still on the Past appointments list (count 1)."""
    _, lead = await _customer_with_lead(db, "booked")
    await _booking(db, lead, "scheduled", datetime.now(UTC) - timedelta(days=1))
    await _other_customer_with_newer_lead(db)
    body = (await client.get("/api/v1/contacts", params={"past_appointment": "true"})).json()
    assert [row["name"] for row in body["contacts"]] == ["Sarah Kim"]
    assert body["past_appointment_count"] == 1


async def test_overview_counts_outcomes(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """The Overview counts jobs completed in the last 30 days and quotes waiting 2+ days."""
    await _customer_with_lead(
        db, "completed", stage_changed_at=datetime.now(UTC) - timedelta(days=3)
    )
    await _customer_with_lead(
        db, "completed", stage_changed_at=datetime.now(UTC) - timedelta(days=45)
    )
    await _customer_with_lead(db, "quoted", stage_changed_at=datetime.now(UTC) - timedelta(days=4))
    body = (await client.get("/api/v1/overview")).json()
    assert body["jobs_completed_30d"] == 1
    assert body["quotes_waiting"] == 1
