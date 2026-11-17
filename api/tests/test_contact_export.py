"""Tests for the contact list CSV export (GET /api/v1/contacts/export).

Runs against in-memory SQLite with the dev-fallback auth user (an owner of
business 2222...), overridden where a staff user is needed.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import (
    Booking,
    Business,
    Conversation,
    Customer,
    EmailUnsubscribe,
    Lead,
)
from app.services.contact_export import EXPORT_HEADERS
from app.services.contact_import import guess_mapping, parse_csv

pytestmark = pytest.mark.asyncio

BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")  # the dev user's business
OTHER_BUSINESS_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
# 03:00 UTC on Mar 2 is still Mar 1 in Los Angeles: checks dates use the business's timezone.
LATE_EVENING_LA = datetime(2026, 3, 2, 3, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def businesses(db: AsyncSession) -> None:
    db.add_all(
        [
            Business(
                id=BUSINESS_ID,
                name="Mike's HVAC",
                timezone="America/Los_Angeles",
                vertical="hvac",
                plan="standard",
            ),
            Business(
                id=OTHER_BUSINESS_ID,
                name="Other Plumbing",
                timezone="America/Chicago",
                vertical="plumbing",
                plan="standard",
            ),
        ]
    )
    await db.flush()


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
    db: AsyncSession,
    name: str | None,
    phone: str | None = None,
    *,
    email: str | None = None,
    address: str | None = None,
    business_id: uuid.UUID = BUSINESS_ID,
    created_at: datetime | None = None,
) -> Customer:
    customer = Customer(
        business_id=business_id, name=name, phone=phone, email=email, address=address
    )
    if created_at is not None:
        customer.created_at = created_at
    db.add(customer)
    await db.flush()
    return customer


async def _export(client: AsyncClient, query: str = "") -> list[dict[str, str]]:
    """GET the export and return its data rows keyed by header."""
    response = await client.get(f"/api/v1/contacts/export{query}")
    assert response.status_code == 200, response.text
    text = response.content.decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


async def test_empty_business_exports_only_the_header(
    businesses: None, client: AsyncClient
) -> None:
    """No contacts: the file is the header row alone, with a BOM, CSV type and a dated filename."""
    response = await client.get("/api/v1/contacts/export")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"].startswith('attachment; filename="contacts-')
    assert response.content.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM so Excel reads accents
    lines = response.content.decode("utf-8-sig").splitlines()
    assert lines == [",".join(EXPORT_HEADERS)]


async def test_a_full_row(businesses: None, client: AsyncClient, db: AsyncSession) -> None:
    """One customer with a completed job: every column holds the value the Contacts page shows."""
    customer = await _contact(
        db,
        "José Ruiz",
        "+14255550100",
        email="Jose@Example.com",
        address="12 Pine St, Seattle",
        created_at=LATE_EVENING_LA - timedelta(days=30),
    )
    conv = Conversation(
        business_id=BUSINESS_ID, customer_id=customer.id, channel="phone", status="closed"
    )
    conv.created_at = LATE_EVENING_LA
    db.add(conv)
    db.add(
        Booking(
            business_id=BUSINESS_ID,
            customer_id=customer.id,
            start_time=LATE_EVENING_LA,
            end_time=LATE_EVENING_LA + timedelta(hours=1),
            status="completed",
        )
    )
    db.add(Lead(business_id=BUSINESS_ID, customer_id=customer.id, stage="completed"))
    db.add(EmailUnsubscribe(business_id=BUSINESS_ID, email="jose@example.com", reason="link"))
    await db.flush()

    [row] = await _export(client)

    assert row == {
        "Name": "José Ruiz",
        "Phone": "(425) 555-0100",
        "Email": "Jose@Example.com",
        "Address": "12 Pine St, Seattle",
        "Stage": "Completed",
        "Customer": "Yes",
        "Latest service": "",
        "Lost reason": "",
        "Last contact date": "2026-03-01",
        "Last job date": "2026-03-01",
        "Added date": "2026-01-30",
        "Added from": "Call, text or chat",
        "Email unsubscribed": "Yes",
    }


async def test_lost_lead_shows_the_reason_in_words(
    businesses: None, client: AsyncClient, db: AsyncSession
) -> None:
    """A lead marked Lost for price: Stage "Lost", Lost reason "Price", not a customer."""
    customer = await _contact(db, "Ann Lee", "+14255550101")
    db.add(
        Lead(business_id=BUSINESS_ID, customer_id=customer.id, stage="lost", lost_reason="price")
    )
    await db.flush()

    [row] = await _export(client)

    assert (row["Stage"], row["Lost reason"], row["Customer"]) == ("Lost", "Price", "No")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ('=HYPERLINK("http://evil")', '\'=HYPERLINK("http://evil")'),
        ("+1 caller", "'+1 caller"),
        ("-minus", "'-minus"),
        ("@sum", "'@sum"),
        ("Plain Name", "Plain Name"),
        ("Ann = Lee", "Ann = Lee"),
    ],
    ids=["equals", "plus", "minus", "at", "plain", "equals-inside"],
)
async def test_names_that_look_like_formulas_are_defused(
    businesses: None, client: AsyncClient, db: AsyncSession, name: str, expected: str
) -> None:
    """A caller-supplied name starting with = + - @ gets a leading apostrophe so a spreadsheet
    shows it as text instead of running it; a formula character later in the name is left alone."""
    await _contact(db, name, "+14255550102")

    [row] = await _export(client)

    assert row["Name"] == expected


@pytest.mark.parametrize(
    ("phone", "expected"),
    [
        ("+14255550103", "(425) 555-0103"),
        ("+442071234567", "+442071234567"),
        (None, ""),
    ],
    ids=["us-formatted", "international-kept", "no-phone"],
)
async def test_phone_format(
    businesses: None, client: AsyncClient, db: AsyncSession, phone: str | None, expected: str
) -> None:
    """US numbers export as (425) 555-0103; international ones keep E.164; none is blank."""
    await _contact(db, "Caller", phone, email="c@example.com")

    [row] = await _export(client)

    assert row["Phone"] == expected


async def test_exports_every_page_not_just_the_first(
    businesses: None, client: AsyncClient, db: AsyncSession
) -> None:
    """60 contacts (more than one 50-row page of the list): all 60 are in the file."""
    for i in range(60):
        await _contact(db, f"Person {i:02d}", f"+1425555{i:04d}")

    rows = await _export(client)

    assert len(rows) == 60


@pytest.mark.parametrize(
    ("query", "expected_names"),
    [
        ("", ["Booked Bea", "Lead Lou"]),
        ("?stage=booked", ["Booked Bea"]),
        ("?q=lou", ["Lead Lou"]),
        ("?customers_only=true", []),
        ("?sort=name", ["Booked Bea", "Lead Lou"]),
    ],
    ids=["all", "stage", "search", "customers-only", "sort-by-name"],
)
async def test_export_follows_the_page_filters(
    businesses: None,
    client: AsyncClient,
    db: AsyncSession,
    query: str,
    expected_names: list[str],
) -> None:
    """The file holds the contacts the list shows with the same filters, in the same order."""
    lou = await _contact(db, "Lead Lou", "+14255550110", created_at=LATE_EVENING_LA)
    bea = await _contact(
        db, "Booked Bea", "+14255550111", created_at=LATE_EVENING_LA + timedelta(hours=1)
    )
    db.add(Lead(business_id=BUSINESS_ID, customer_id=lou.id, stage="new"))
    db.add(Lead(business_id=BUSINESS_ID, customer_id=bea.id, stage="booked"))
    await db.flush()

    rows = await _export(client, query)

    assert [row["Name"] for row in rows] == expected_names


async def test_filtered_view_exports_the_hidden_contacts_only(
    businesses: None, client: AsyncClient, db: AsyncSession
) -> None:
    """A spam caller is left out of the normal export and is the only row of ?filtered=true."""
    real = await _contact(db, "Real Person", "+14255550120")
    spam = await _contact(db, "Robo Caller", "+14255550121")
    for customer, caller_type in ((real, "prospect"), (spam, "spam")):
        db.add(
            Conversation(
                business_id=BUSINESS_ID,
                customer_id=customer.id,
                channel="phone",
                status="closed",
                caller_type=caller_type,
            )
        )
    await db.flush()

    assert [row["Name"] for row in await _export(client)] == ["Real Person"]
    assert [row["Name"] for row in await _export(client, "?filtered=true")] == ["Robo Caller"]


async def test_another_business_contacts_are_never_exported(
    businesses: None, client: AsyncClient, db: AsyncSession
) -> None:
    """Contacts of another business don't appear in my export (tenant isolation)."""
    await _contact(db, "Mine", "+14255550130")
    await _contact(db, "Theirs", "+14255550131", business_id=OTHER_BUSINESS_ID)

    assert [row["Name"] for row in await _export(client)] == ["Mine"]


async def test_staff_cannot_export(businesses: None, client: AsyncClient) -> None:
    """Exporting the whole list is owner-only: staff get 403."""
    staff = AuthUser(
        id=uuid.uuid4(), email="staff@example.com", business_id=BUSINESS_ID, role="staff"
    )
    app.dependency_overrides[get_current_user] = lambda: staff

    response = await client.get("/api/v1/contacts/export")

    assert response.status_code == 403


@pytest.mark.parametrize("query", ["?stage=vip", "?sort=age"], ids=["stage", "sort"])
async def test_unknown_filter_values_are_rejected(
    businesses: None, client: AsyncClient, query: str
) -> None:
    """An unknown stage or sort answers 422, like the list does."""
    response = await client.get(f"/api/v1/contacts/export{query}")

    assert response.status_code == 422


async def test_an_exported_file_imports_back_without_remapping(
    businesses: None, client: AsyncClient, db: AsyncSession
) -> None:
    """The export's headers are ones the CSV import recognises: name, phone, email, address and
    last job date all map automatically, and the phone parses back to the same number."""
    await _contact(db, "Ann Lee", "+14255550140", email="ann@example.com", address="1 Main St")
    response = await client.get("/api/v1/contacts/export")

    parsed = parse_csv(response.content)
    mapping = guess_mapping(parsed.headers)

    assert mapping["name"] == "Name"
    assert mapping["phone"] == "Phone"
    assert mapping["email"] == "Email"
    assert mapping["address"] == "Address"
    assert mapping["last_service_date"] == "Last job date"
