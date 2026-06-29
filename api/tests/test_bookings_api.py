"""HTTP smoke tests for /api/v1/bookings and /api/v1/availability.

Uses an in-memory SQLite DB. We override the production get_db dependency
to share the test session so the request handler sees the seeded data.
"""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta, timezone

import pytest
import pytest_asyncio
import zoneinfo
from httpx import ASGITransport, AsyncClient

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import Business, Customer, Lead, Provider, ProviderAvailability, ServiceCatalogItem

pytestmark = pytest.mark.asyncio

PT = zoneinfo.ZoneInfo("America/Los_Angeles")
TEST_BIZ_ID = uuid.UUID("b00b0002-2222-4222-8222-222222222222")
TEST_USER_ID = uuid.UUID("b00b0003-3333-4333-8333-333333333333")


def _next_monday_10am_pt() -> datetime:
    today = datetime.now(tz=PT).date()
    days = (0 - today.weekday()) % 7 or 7
    mon = today + timedelta(days=days)
    return datetime.combine(mon, time(10, 0), tzinfo=PT).astimezone(timezone.utc)


@pytest_asyncio.fixture
async def client(db):
    """AsyncClient with get_db + get_current_user overridden to use our test session."""
    biz = Business(
        id=TEST_BIZ_ID,
        name="Test",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="pilot",
    )
    db.add(biz)
    svc = ServiceCatalogItem(
        id=uuid.uuid4(),
        business_id=TEST_BIZ_ID,
        name="AC Tune-Up",
        duration_min=60,
    )
    db.add(svc)
    prov = Provider(id=uuid.uuid4(), business_id=TEST_BIZ_ID, name="Mike", skills_json=["ac"])
    db.add(prov)
    await db.flush()
    for wd in range(0, 5):
        db.add(
            ProviderAvailability(
                id=uuid.uuid4(),
                provider_id=prov.id,
                weekday=wd,
                start_time=time(8, 0),
                end_time=time(18, 0),
            )
        )
    await db.flush()

    async def override_get_db():
        yield db

    def override_get_current_user():
        return AuthUser(
            id=TEST_USER_ID, email="t@e.com", business_id=TEST_BIZ_ID, role="owner"
        )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_current_user
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as c:
            yield c, svc.id, prov.id
    finally:
        app.dependency_overrides.clear()


async def test_availability_endpoint_returns_slots(client):
    c, service_id, _ = client
    mon = _next_monday_10am_pt() - timedelta(hours=2)  # Monday 8am PT
    resp = await c.get(
        "/api/v1/availability",
        params={
            "service_id": str(service_id),
            "date_from": mon.isoformat(),
            "date_to": (mon + timedelta(days=1)).isoformat(),
        },
    )
    assert resp.status_code == 200, resp.text
    slots = resp.json()
    assert len(slots) > 0
    assert {"start_time", "end_time", "provider_id", "provider_name"}.issubset(slots[0])


async def test_create_then_cancel_booking(client):
    c, service_id, provider_id = client
    start = _next_monday_10am_pt()
    end = start + timedelta(hours=1)

    create_resp = await c.post(
        "/api/v1/bookings",
        json={
            "service_id": str(service_id),
            "provider_id": str(provider_id),
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    booking = create_resp.json()
    assert booking["status"] == "scheduled"
    assert booking["external_system"] == "native"

    booking_id = booking["id"]
    cancel_resp = await c.post(f"/api/v1/bookings/{booking_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"


async def test_resync_without_google_returns_409(client):
    """Retrying sync with no Google Calendar connected is a clear 409, not a 500."""
    c, service_id, provider_id = client
    start = _next_monday_10am_pt()
    create_resp = await c.post(
        "/api/v1/bookings",
        json={
            "service_id": str(service_id),
            "provider_id": str(provider_id),
            "start_time": start.isoformat(),
            "end_time": (start + timedelta(hours=1)).isoformat(),
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    booking_id = create_resp.json()["id"]

    resp = await c.post(f"/api/v1/bookings/{booking_id}/resync")
    assert resp.status_code == 409, resp.text
    assert "reconnect" in resp.json()["detail"].lower()


async def test_resync_unknown_booking_returns_404(client):
    c, _, _ = client
    resp = await c.post(f"/api/v1/bookings/{uuid.uuid4()}/resync")
    assert resp.status_code == 404, resp.text


async def test_resync_cancelled_booking_returns_409(client):
    """A cancelled booking must never be re-pushed to the calendar."""
    c, service_id, provider_id = client
    start = _next_monday_10am_pt()
    create_resp = await c.post(
        "/api/v1/bookings",
        json={
            "service_id": str(service_id),
            "provider_id": str(provider_id),
            "start_time": start.isoformat(),
            "end_time": (start + timedelta(hours=1)).isoformat(),
        },
    )
    booking_id = create_resp.json()["id"]
    await c.post(f"/api/v1/bookings/{booking_id}/cancel")

    resp = await c.post(f"/api/v1/bookings/{booking_id}/resync")
    assert resp.status_code == 409, resp.text
    assert "cancelled" in resp.json()["detail"].lower()


async def test_create_booking_overlap_returns_409(client):
    c, service_id, provider_id = client
    start = _next_monday_10am_pt()
    end = start + timedelta(hours=1)
    body = {
        "service_id": str(service_id),
        "provider_id": str(provider_id),
        "start_time": start.isoformat(),
        "end_time": end.isoformat(),
    }
    assert (await c.post("/api/v1/bookings", json=body)).status_code == 201
    overlap = await c.post("/api/v1/bookings", json=body)
    assert overlap.status_code == 409


async def test_reschedule_booking(client):
    c, service_id, provider_id = client
    start = _next_monday_10am_pt()
    end = start + timedelta(hours=1)
    created = await c.post(
        "/api/v1/bookings",
        json={
            "service_id": str(service_id),
            "provider_id": str(provider_id),
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
        },
    )
    booking_id = created.json()["id"]

    new_start = start + timedelta(hours=3)
    new_end = new_start + timedelta(hours=1)
    resp = await c.post(
        f"/api/v1/bookings/{booking_id}/reschedule",
        json={
            "start_time": new_start.isoformat(),
            "end_time": new_end.isoformat(),
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "scheduled"
    assert body["start_time"].startswith(new_start.isoformat()[:19])


async def test_reschedule_to_conflicting_slot_returns_409(client):
    """Rescheduling into another booking's window should yield 409."""
    c, service_id, provider_id = client
    start = _next_monday_10am_pt()

    booking_a = (
        await c.post(
            "/api/v1/bookings",
            json={
                "service_id": str(service_id),
                "provider_id": str(provider_id),
                "start_time": start.isoformat(),
                "end_time": (start + timedelta(hours=1)).isoformat(),
            },
        )
    ).json()

    booking_b_start = start + timedelta(hours=3)
    booking_b = (
        await c.post(
            "/api/v1/bookings",
            json={
                "service_id": str(service_id),
                "provider_id": str(provider_id),
                "start_time": booking_b_start.isoformat(),
                "end_time": (booking_b_start + timedelta(hours=1)).isoformat(),
            },
        )
    ).json()

    # Reschedule B onto A's slot — should conflict
    resp = await c.post(
        f"/api/v1/bookings/{booking_b['id']}/reschedule",
        json={
            "start_time": start.isoformat(),
            "end_time": (start + timedelta(hours=1)).isoformat(),
        },
    )
    assert resp.status_code == 409


async def test_list_bookings(client, db):
    """GET /bookings returns the created booking and filters by business."""
    c, service_id, provider_id = client
    start = _next_monday_10am_pt()
    customer = Customer(
        id=uuid.uuid4(),
        business_id=TEST_BIZ_ID,
        name="Robert Jones",
        phone="2061236622",
        address="123 Fourth Street, Seattle, WA 98102",
    )
    lead = Lead(
        id=uuid.uuid4(),
        business_id=TEST_BIZ_ID,
        customer_id=customer.id,
        service_id=service_id,
        stage="booked",
    )
    db.add_all([customer, lead])
    await db.flush()

    await c.post(
        "/api/v1/bookings",
        json={
            "lead_id": str(lead.id),
            "customer_id": str(customer.id),
            "service_id": str(service_id),
            "provider_id": str(provider_id),
            "start_time": start.isoformat(),
            "end_time": (start + timedelta(hours=1)).isoformat(),
        },
    )
    resp = await c.get("/api/v1/bookings")
    assert resp.status_code == 200
    bookings = resp.json()
    assert len(bookings) == 1
    assert bookings[0]["status"] == "scheduled"
    assert bookings[0]["customer_name"] == "Robert Jones"
    assert bookings[0]["customer_phone"] == "2061236622"
    assert bookings[0]["customer_address"] == "123 Fourth Street, Seattle, WA 98102"
    assert bookings[0]["service_name"] == "AC Tune-Up"
    assert bookings[0]["provider_name"] == "Mike"
    assert bookings[0]["lead_id"] == str(lead.id)


async def test_get_single_booking(client):
    """GET /bookings/{id} returns the booking; wrong ID returns 404."""
    c, service_id, provider_id = client
    start = _next_monday_10am_pt()
    created = (
        await c.post(
            "/api/v1/bookings",
            json={
                "service_id": str(service_id),
                "provider_id": str(provider_id),
                "start_time": start.isoformat(),
                "end_time": (start + timedelta(hours=1)).isoformat(),
            },
        )
    ).json()

    resp = await c.get(f"/api/v1/bookings/{created['id']}")
    assert resp.status_code == 200
    assert resp.json()["id"] == created["id"]

    missing = await c.get(f"/api/v1/bookings/{uuid.uuid4()}")
    assert missing.status_code == 404


async def test_availability_filtered_by_provider(client):
    """provider_id query param restricts slots to that provider only."""
    c, service_id, provider_id = client
    mon = _next_monday_10am_pt() - timedelta(hours=2)  # Monday 8am PT
    resp = await c.get(
        "/api/v1/availability",
        params={
            "service_id": str(service_id),
            "date_from": mon.isoformat(),
            "date_to": (mon + timedelta(days=1)).isoformat(),
            "provider_id": str(provider_id),
        },
    )
    assert resp.status_code == 200
    slots = resp.json()
    assert len(slots) > 0
    assert all(s["provider_id"] == str(provider_id) for s in slots)
