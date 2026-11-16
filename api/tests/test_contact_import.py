"""CSV import and merge (Contacts M4).

Covers reading files, guessing columns, the matching rules (email, phone plus
a compatible name, same phone with a different name), applying an import, the
API's owner-only and confirmation rules, and merging two contacts.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import Booking, Business, ContactEdit, ContactImport, Conversation, Customer, Lead
from app.services.contact_import import (
    MAX_IMPORT_ROWS,
    ImportFileError,
    guess_mapping,
    parse_csv,
    plan_import,
    validate_mapping,
)

pytestmark = pytest.mark.asyncio

BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")  # the dev user's business
OTHER_BUSINESS_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


@pytest_asyncio.fixture
async def business(db: AsyncSession) -> Business:
    biz = Business(
        id=BUSINESS_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add_all(
        [
            biz,
            Business(
                id=OTHER_BUSINESS_ID, name="Other", timezone="UTC", vertical="hvac", plan="standard"
            ),
        ]
    )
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


def _sign_in_as(role: str) -> None:
    user = AuthUser(
        id=uuid.uuid4(), email=f"{role}@example.com", business_id=BUSINESS_ID, role=role
    )
    app.dependency_overrides[get_current_user] = lambda: user


async def _contact(
    db: AsyncSession,
    name: str | None,
    phone: str | None,
    email: str | None = None,
    business_id: uuid.UUID = BUSINESS_ID,
) -> Customer:
    customer = Customer(business_id=business_id, name=name, phone=phone, email=email)
    db.add(customer)
    await db.flush()
    return customer


def _csv(*lines: str) -> bytes:
    return ("\n".join(lines) + "\n").encode()


HEADER = "Name,Phone,Email,Address,Last Service"


# ── Reading the file ─────────────────────────────────────────────


async def test_reads_excel_utf8_with_bom_and_drops_blank_lines() -> None:
    """An Excel "CSV UTF-8" export starts with a BOM; it's read cleanly, blank lines dropped."""
    parsed = parse_csv("﻿Name,Phone\nAna,4255550100\n\n,\n".encode())
    assert parsed.headers == ["Name", "Phone"]
    assert parsed.rows == [["Ana", "4255550100"]]


async def test_reads_latin1_exports() -> None:
    """Older exports in Latin-1 (José) are read instead of failing."""
    parsed = parse_csv("Name,Phone\nJosé,4255550100\n".encode("latin-1"))
    assert parsed.rows[0][0] == "José"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        pytest.param(b"", "empty", id="empty-file"),
        pytest.param(b",,\n", "empty", id="only-blank-cells"),
        pytest.param(
            ("Name\n" + "x\n" * (MAX_IMPORT_ROWS + 1)).encode(), "the most is", id="too-many-rows"
        ),
    ],
)
async def test_unusable_files_are_explained(data: bytes, message: str) -> None:
    """Table: files that can't be imported, and words the owner sees about why."""
    with pytest.raises(ImportFileError, match=message):
        parse_csv(data)


async def test_guesses_common_column_names() -> None:
    """Typical export headers map themselves, including first/last name columns."""
    mapping = guess_mapping(
        [
            "First Name",
            "Last Name",
            "Phone Number",
            "E-mail",
            "Service Address",
            "Last Service Date",
            "Notes",
        ]
    )
    assert mapping == {
        "name": None,
        "first_name": "First Name",
        "last_name": "Last Name",
        "phone": "Phone Number",
        "email": "E-mail",
        "address": "Service Address",
        "last_service_date": "Last Service Date",
    }


async def test_a_file_needs_a_phone_or_email_column() -> None:
    """With neither a phone nor an email column, nobody could be matched or reached."""
    with pytest.raises(ImportFileError, match="phone numbers or"):
        validate_mapping({"name": "Name"}, ["Name", "Notes"])


# ── Matching rules ───────────────────────────────────────────────


async def _plan(db: AsyncSession, *lines: str):  # noqa: ANN202
    parsed = parse_csv(_csv(HEADER, *lines))
    return await plan_import(
        db, BUSINESS_ID, parsed, validate_mapping(guess_mapping(parsed.headers), parsed.headers)
    )


@pytest.mark.parametrize(
    ("existing", "row", "outcome"),
    [
        pytest.param(None, "Ana Lopez,425-555-0100,,,", "new", id="unknown-person-is-new"),
        pytest.param(
            ("Sarah Kim", "+12065550123", "sarah@example.com"),
            "S. Kim,,SARAH@example.com,,",
            "update",
            id="same-email-is-same-person",
        ),
        pytest.param(
            ("Tom", "+14255550100", None),
            "Tom Baker,(425) 555-0100,,,",
            "update",
            id="same-phone-compatible-name",
        ),
        pytest.param(
            ("Tom Baker", "+14255550100", None),
            "Susan Baker,425.555.0100,,,",
            "possible_duplicate",
            id="same-phone-other-name-household",
        ),
        pytest.param(None, "No Contact,,,123 Main St,", "skip", id="no-phone-or-email"),
        pytest.param(
            None, "Garbled,555-0100,not-an-email,,", "skip", id="unusable-phone-and-email"
        ),
    ],
)
async def test_matching_rules(
    db: AsyncSession,
    business: Business,
    existing: tuple[str, str, str | None] | None,
    row: str,
    outcome: str,
) -> None:
    """Table: a contact already in Avansa (if any), one CSV row, and what importing
    the row does. Email matches; phone matches only with a compatible name; same
    phone with another name is flagged, not merged."""
    if existing:
        await _contact(db, *existing)
    plan = await _plan(db, row)
    assert [r.outcome for r in plan.rows] == [outcome]


async def test_matching_ignores_other_businesses(db: AsyncSession, business: Business) -> None:
    """Another business's contact with the same phone isn't a match (tenant isolation)."""
    await _contact(db, "Tom Baker", "+14255550100", business_id=OTHER_BUSINESS_ID)
    plan = await _plan(db, "Tom Baker,4255550100,,,")
    assert plan.rows[0].outcome == "new"


async def test_a_person_listed_twice_in_the_file_is_added_once(
    db: AsyncSession, business: Business
) -> None:
    """The first row of the file is new; a later row with the same email updates it
    (regression: an earlier row at index 0 must still be found)."""
    plan = await _plan(db, "Ana Lopez,,ana@example.com,,", "Ana Lopez,4255550100,ANA@example.com,,")
    assert [r.outcome for r in plan.rows] == ["new", "update"]
    assert plan.rows[1].match_row_index == 0


# ── Running an import (API) ──────────────────────────────────────


def _files(data: bytes) -> dict[str, tuple[str, bytes, str]]:
    return {"file": ("customers.csv", data, "text/csv")}


async def test_preview_saves_nothing_and_reports_counts(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """The preview shows the guessed columns and what would happen, and writes nothing."""
    await _contact(db, "Tom Baker", "+14255550100")
    data = _csv(HEADER, "Ana Lopez,2065550111,,,", "Susan Baker,4255550100,,,", "Nobody,,,,")
    resp = await client.post("/api/v1/contacts/import/preview", files=_files(data))
    assert resp.status_code == 200
    body = resp.json()
    assert (body["new_count"], body["possible_duplicate_count"], body["skip_count"]) == (1, 1, 1)
    assert body["mapping"]["phone"] == "Phone"
    assert body["possible_duplicates"][0]["match_name"] == "Tom Baker"
    assert "Mike's HVAC" in body["confirmation_text"]
    assert len((await db.execute(select(Customer))).scalars().all()) == 1


async def test_import_needs_the_confirmation(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Without the confirmation ticked, nothing is imported (422)."""
    resp = await client.post(
        "/api/v1/contacts/import",
        files=_files(_csv(HEADER, "Ana,2065550111,,,")),
        data={"confirmed": "false"},
    )
    assert resp.status_code == 422
    assert (await db.execute(select(Customer))).scalars().all() == []


async def test_import_adds_new_contacts_as_email_only_imports(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """A confirmed import adds contacts marked source=import, with the past-customer
    badge and last service date, and keeps the confirmation as the consent record."""
    data = _csv(HEADER, "Ana Lopez,2065550111,ana@example.com,1 Main St,2026-03-14")
    resp = await client.post(
        "/api/v1/contacts/import",
        files=_files(data),
        data={"confirmed": "true", "past_customers": "true"},
    )
    assert resp.status_code == 201
    assert (resp.json()["created_count"], resp.json()["rows_total"]) == (1, 1)

    record = (await db.execute(select(ContactImport))).scalar_one()
    assert record.uploaded_by_email == "avansa.biz1@gmail.com"
    assert "email only, never marketing texts" in record.confirmation_text
    row = (await client.get("/api/v1/contacts")).json()["contacts"][0]
    assert (row["source"], row["is_customer"], row["stage"]) == ("import", True, None)
    assert row["last_job_at"].startswith("2026-03-14")


async def test_import_fills_gaps_but_never_overwrites(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """A matched contact gets its empty fields filled (recorded in its edit history),
    while the fuller name the AI already captured ("Sarah Kim", not the file's "Sarah") is kept."""
    existing = await _contact(db, "Sarah Kim", "+12065550123")
    data = _csv(HEADER, "Sarah,2065550123,sarah@example.com,5 Pine St,")
    resp = await client.post(
        "/api/v1/contacts/import", files=_files(data), data={"confirmed": "true"}
    )
    assert resp.json()["updated_count"] == 1
    await db.refresh(existing)
    assert (existing.name, existing.email, existing.address) == (
        "Sarah Kim",
        "sarah@example.com",
        "5 Pine St",
    )
    edits = (
        (await db.execute(select(ContactEdit).where(ContactEdit.customer_id == existing.id)))
        .scalars()
        .all()
    )
    assert sorted(edit.field for edit in edits) == ["address", "email"]


@pytest.mark.parametrize(
    ("add_possible_duplicates", "contacts_after"),
    [
        pytest.param("true", 2, id="household-member-added"),
        pytest.param("false", 1, id="household-member-skipped"),
    ],
)
async def test_owner_decides_on_possible_duplicates(
    client: AsyncClient,
    db: AsyncSession,
    business: Business,
    add_possible_duplicates: str,
    contacts_after: int,
) -> None:
    """Same phone, different name: added as a separate contact by default, or skipped."""
    await _contact(db, "Tom Baker", "+14255550100")
    data = _csv(HEADER, "Susan Baker,4255550100,,,")
    resp = await client.post(
        "/api/v1/contacts/import",
        files=_files(data),
        data={"confirmed": "true", "add_possible_duplicates": add_possible_duplicates},
    )
    assert resp.status_code == 201
    assert len((await db.execute(select(Customer))).scalars().all()) == contacts_after


async def test_owner_can_pick_the_columns(client: AsyncClient, business: Business) -> None:
    """When the guess is wrong, the owner's column choices are used."""
    data = _csv("Who,Cell", "Ana Lopez,2065550111")
    mapping = json.dumps({"name": "Who", "phone": "Cell"})
    body = (
        await client.post(
            "/api/v1/contacts/import/preview", files=_files(data), data={"mapping": mapping}
        )
    ).json()
    assert body["new_count"] == 1
    assert body["mapping"]["name"] == "Who"


@pytest.mark.parametrize(
    "path",
    ["/api/v1/contacts/import/preview", "/api/v1/contacts/import"],
    ids=["preview", "import"],
)
async def test_import_is_owner_only(client: AsyncClient, business: Business, path: str) -> None:
    """Staff can't preview or run an import (403)."""
    _sign_in_as("staff")
    resp = await client.post(
        path, files=_files(_csv(HEADER, "Ana,2065550111,,,")), data={"confirmed": "true"}
    )
    assert resp.status_code == 403


# ── Merge ────────────────────────────────────────────────────────


async def test_merge_moves_everything_and_uses_the_owners_picks(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Merging a chat contact into a call contact: the owner keeps one name and takes
    the other's phone; the empty email is filled; conversations, leads and bookings
    move over; the merged-in contact is gone; the changes are in the edit history."""
    keep = await _contact(db, "Sarah Kim", "+12065550123")
    other = await _contact(db, "Sara Kim", "+14255550199", email="sarah@example.com")
    other.is_past_customer = True
    conv = Conversation(
        business_id=BUSINESS_ID, customer_id=other.id, channel="chat", status="closed"
    )
    lead = Lead(business_id=BUSINESS_ID, customer_id=other.id, stage="new")
    booking = Booking(
        business_id=BUSINESS_ID,
        customer_id=other.id,
        start_time=datetime(2026, 11, 1, tzinfo=UTC),
        end_time=datetime(2026, 11, 1, 1, tzinfo=UTC),
        status="completed",
    )
    db.add_all([conv, lead, booking])
    await db.flush()

    resp = await client.post(
        f"/api/v1/contacts/{keep.id}/merge",
        json={"other_id": str(other.id), "take_from_other": ["phone"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert (body["name"], body["phone"], body["email"]) == (
        "Sarah Kim",
        "+14255550199",
        "sarah@example.com",
    )
    assert body["is_customer"] is True
    assert (
        len(body["conversations"]) == 1 and len(body["leads"]) == 1 and len(body["bookings"]) == 1
    )
    assert {edit["field"] for edit in body["edits"]} == {"phone", "email"}
    assert await db.get(Customer, other.id) is None


@pytest.mark.parametrize(
    ("other", "role", "status_code"),
    [
        pytest.param("self", "owner", 422, id="merge-with-itself"),
        pytest.param("other-business", "owner", 404, id="another-business-contact"),
        pytest.param("mine", "staff", 403, id="staff-cannot-merge"),
    ],
)
async def test_merge_refusals(
    client: AsyncClient,
    db: AsyncSession,
    business: Business,
    other: str,
    role: str,
    status_code: int,
) -> None:
    """Table: merges that are refused, and the answer. Nothing is deleted."""
    keep = await _contact(db, "Sarah Kim", "+12065550123")
    target = {
        "self": keep,
        "other-business": await _contact(db, "X", "+12065550124", business_id=OTHER_BUSINESS_ID),
        "mine": await _contact(db, "Y", "+12065550125"),
    }[other]
    _sign_in_as(role)
    resp = await client.post(f"/api/v1/contacts/{keep.id}/merge", json={"other_id": str(target.id)})
    assert resp.status_code == status_code
    assert await db.get(Customer, target.id) is not None
