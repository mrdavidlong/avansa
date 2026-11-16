"""Services can require provider skills, and only matching providers are offered.

Scenario used throughout: an eye clinic where Dr. Wong does dry-eye treatment
and Dr. Amy doesn't; both do comprehensive exams. "RF Dry Eye Treatment"
requires the "dry_eye" skill; "Comprehensive Eye Exam" requires nothing.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import pytest
import pytest_asyncio
import pytz
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.booking import AvailabilityRequest as BookingAvailabilityRequest
from app.adapters.booking import NativeCalendarAdapter as BookingNativeAdapter
from app.agents.adapters import AvailabilityRequest as AgentAvailabilityRequest
from app.agents.adapters import NativeCalendarAdapter as AgentNativeAdapter
from app.agents.context import current_business_id, current_conversation_id, db_session
from app.agents.tools.booking_tools import create_booking, get_availability
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import (
    Booking,
    Business,
    Conversation,
    Lead,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    provider_can_perform,
)
from app.schemas import ServiceCatalogItemUpdate

pytestmark = pytest.mark.asyncio

PT = pytz.timezone("America/Los_Angeles")
# UUIDs carry hex letters on purpose: aiosqlite reads all-digit ones as floats.
CLINIC_ID = uuid.UUID("c11c0001-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OTHER_BUSINESS_ID = uuid.UUID("c11c0002-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
OWNER_ID = uuid.UUID("c11c0003-cccc-4ccc-8ccc-cccccccccccc")


@dataclass
class Clinic:
    """IDs of the seeded eye clinic's rows."""

    dry_eye_service_id: uuid.UUID  # requires "dry_eye"
    exam_service_id: uuid.UUID  # requires nothing
    wong_id: uuid.UUID  # has dry_eye
    amy_id: uuid.UUID  # lacks dry_eye
    work_day: date  # a weekday a week out that both doctors work, 9am-12pm


@pytest_asyncio.fixture
async def clinic(db: AsyncSession) -> Clinic:
    """Seed the eye clinic described in the module docstring."""
    work_day = date.today() + timedelta(days=7)
    db.add(
        Business(
            id=CLINIC_ID,
            name="Vision Plus",
            timezone="America/Los_Angeles",
            vertical="optometry",
            plan="standard",
            settings_json={"booking_mode": "calendar"},
        )
    )
    dry_eye = ServiceCatalogItem(
        id=uuid.uuid4(),
        business_id=CLINIC_ID,
        name="RF Dry Eye Treatment",
        duration_min=60,
        required_skills_json=["dry_eye"],
    )
    exam = ServiceCatalogItem(
        id=uuid.uuid4(),
        business_id=CLINIC_ID,
        name="Comprehensive Eye Exam",
        duration_min=60,
        required_skills_json=[],
    )
    wong = Provider(
        id=uuid.uuid4(),
        business_id=CLINIC_ID,
        name="Dr. Wong",
        skills_json=["comprehensive_exam", "dry_eye"],
    )
    amy = Provider(
        id=uuid.uuid4(),
        business_id=CLINIC_ID,
        name="Dr. Amy",
        skills_json=["comprehensive_exam", "pediatric_eye_care"],
    )
    db.add_all([dry_eye, exam, wong, amy])
    await db.flush()
    for provider in (wong, amy):
        db.add(
            ProviderAvailability(
                provider_id=provider.id,
                weekday=work_day.weekday(),
                start_time=time(9, 0),
                end_time=time(12, 0),
            )
        )
    await db.flush()
    return Clinic(dry_eye.id, exam.id, wong.id, amy.id, work_day)


# ── The matching rule ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("required", "provider_skills", "expected"),
    [
        ([], ["dry_eye"], True),
        ([], {}, True),
        (["dry_eye"], ["comprehensive_exam", "dry_eye"], True),
        (["dry_eye", "glaucoma"], ["dry_eye"], False),
        (["dry_eye"], ["pediatric_eye_care"], False),
        (["Dry Eye "], ["dry_eye"], True),
        (["dry_eye"], {}, False),
    ],
    ids=[
        "no-requirement-anyone-qualifies",
        "no-requirement-provider-with-no-skills-list",
        "has-the-one-required-skill",
        "missing-one-of-two-required-skills",
        "lacks-the-required-skill",
        "case-and-space-vs-underscore-ignored",
        "requirement-but-provider-skills-never-set",
    ],
)
async def test_provider_can_perform(
    required: list[str], provider_skills: list[str] | dict, expected: bool
) -> None:
    """A provider qualifies only when they have every skill the service lists.

    Table: (service's required skills, provider's skills) → qualifies? An empty
    requirement lets anyone through, even a provider whose skills were never
    set (stored as the column default {}).
    """
    service = ServiceCatalogItem(name="Any", required_skills_json=required)
    provider = Provider(name="Any", skills_json=provider_skills)
    assert provider_can_perform(provider, service) is expected


async def test_skill_tags_are_cleaned_on_save() -> None:
    """Owner input ["  Laser", "laser", "", "Skin Consult", "skin_consult"] is
    stored as ["laser", "skin_consult"]: trimmed, lowercased, spaces read as
    underscores, blanks and repeats dropped."""
    update = ServiceCatalogItemUpdate(
        required_skills_json=["  Laser", "laser", "", "Skin Consult", "skin_consult"]
    )
    assert update.required_skills_json == ["laser", "skin_consult"]


# ── Availability (both adapters) ─────────────────────────────────────────────


async def test_agent_availability_only_offers_providers_with_required_skill(
    db: AsyncSession, clinic: Clinic
) -> None:
    """Dry-eye treatment on a day both doctors work: every slot is Dr. Wong's."""
    slots = await AgentNativeAdapter(db).get_availability(
        AgentAvailabilityRequest(
            business_id=str(CLINIC_ID),
            service_id=str(clinic.dry_eye_service_id),
            date_range_start=clinic.work_day,
            date_range_end=clinic.work_day,
        )
    )
    assert slots
    assert {slot.provider_id for slot in slots} == {str(clinic.wong_id)}


async def test_agent_availability_with_no_requirement_offers_everyone(
    db: AsyncSession, clinic: Clinic
) -> None:
    """A comprehensive exam (no required skills) still offers both doctors."""
    slots = await AgentNativeAdapter(db).get_availability(
        AgentAvailabilityRequest(
            business_id=str(CLINIC_ID),
            service_id=str(clinic.exam_service_id),
            date_range_start=clinic.work_day,
            date_range_end=clinic.work_day,
        )
    )
    assert {slot.provider_id for slot in slots} == {str(clinic.wong_id), str(clinic.amy_id)}


async def test_agent_availability_is_empty_when_nobody_has_the_skill(
    db: AsyncSession, clinic: Clinic
) -> None:
    """A service needing "glaucoma" (no doctor has it) returns no slots at all."""
    service = await db.get(ServiceCatalogItem, clinic.dry_eye_service_id)
    service.required_skills_json = ["glaucoma"]
    await db.flush()
    slots = await AgentNativeAdapter(db).get_availability(
        AgentAvailabilityRequest(
            business_id=str(CLINIC_ID),
            service_id=str(clinic.dry_eye_service_id),
            date_range_start=clinic.work_day,
            date_range_end=clinic.work_day,
        )
    )
    assert slots == []


async def test_dashboard_availability_only_offers_providers_with_required_skill(
    db: AsyncSession, clinic: Clinic
) -> None:
    """The adapter behind GET /availability applies the same rule: only Dr. Wong."""
    day_start = PT.localize(datetime.combine(clinic.work_day, time(0, 0)))
    slots = await BookingNativeAdapter(db, CLINIC_ID).get_availability(
        BookingAvailabilityRequest(
            business_id=CLINIC_ID,
            service_id=clinic.dry_eye_service_id,
            date_from=day_start,
            date_to=day_start + timedelta(days=1),
        )
    )
    assert slots
    assert {slot.provider_id for slot in slots} == {clinic.wong_id}


# ── The AI's tools ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("provider_name", "expect_slots_with"),
    [("Dr. Amy", None), ("Dr. Wong", "Dr. Wong")],
    ids=["requested-doctor-lacks-skill", "requested-doctor-has-skill"],
)
async def test_get_availability_with_requested_provider(
    db: AsyncSession, clinic: Clinic, provider_name: str, expect_slots_with: str | None
) -> None:
    """Customer asks for dry-eye treatment with a named doctor.

    Dr. Amy lacks the skill: the tool says she doesn't do it and to offer
    someone else, instead of a misleading "no times". Dr. Wong has it: his
    slots come back as usual.
    """
    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(CLINIC_ID))
    try:
        result = await get_availability.ainvoke(
            {
                "service_type": "Dry Eye",
                "date_preference": clinic.work_day.isoformat(),
                "provider_name": provider_name,
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    if expect_slots_with is None:
        assert "Dr. Amy doesn't do RF Dry Eye Treatment" in result
        assert "another team member" in result
    else:
        slot_lines = [line for line in result.splitlines() if line.strip()[:2] in ("1.", "2.")]
        assert slot_lines
        assert all(f"with {expect_slots_with}" in line for line in slot_lines)


async def test_create_booking_refuses_provider_without_required_skill(
    db: AsyncSession, clinic: Clinic
) -> None:
    """Booking dry-eye treatment with Dr. Amy at 9am (she is free then) is
    refused as "not currently available", and no booking row is written."""
    lead_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    db.add(Lead(id=lead_id, business_id=CLINIC_ID, stage="new"))
    db.add(
        Conversation(
            id=conversation_id,
            business_id=CLINIC_ID,
            lead_id=lead_id,
            channel="web_chat",
            status="open",
        )
    )
    await db.flush()
    nine_am = PT.localize(datetime.combine(clinic.work_day, time(9, 0)))

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(CLINIC_ID))
    token_conv = current_conversation_id.set(str(conversation_id))
    try:
        result = await create_booking.ainvoke(
            {
                "lead_id": str(lead_id),
                "provider_id": str(clinic.amy_id),
                "service_type": "RF Dry Eye Treatment",
                "start_time": nine_am.isoformat(),
            }
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)

    assert "not currently available" in result
    assert (await db.execute(select(Booking))).scalars().all() == []


# ── Settings API ─────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def owner_client(db: AsyncSession, clinic: Clinic):
    """HTTP client signed in as the clinic's owner, sharing the test session."""

    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: AuthUser(
        id=OWNER_ID, email="owner@example.com", business_id=CLINIC_ID, role="owner"
    )
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def test_owner_sets_and_clears_a_services_required_skills(
    owner_client: AsyncClient, clinic: Clinic
) -> None:
    """PATCH the exam with [" Glaucoma "] saves ["glaucoma"]; PATCH [] clears it;
    the services list returns the field."""
    url = f"/api/v1/services/{clinic.exam_service_id}"
    resp = await owner_client.patch(url, json={"required_skills_json": [" Glaucoma "]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["required_skills_json"] == ["glaucoma"]

    resp = await owner_client.patch(url, json={"required_skills_json": []})
    assert resp.json()["required_skills_json"] == []

    listed = {s["name"]: s for s in (await owner_client.get("/api/v1/services")).json()}
    assert listed["RF Dry Eye Treatment"]["required_skills_json"] == ["dry_eye"]


async def test_new_service_can_be_created_with_required_skills(
    owner_client: AsyncClient,
) -> None:
    """POST a service with ["Laser"] stores ["laser"]; one sent without the
    field gets [] (anyone can do it)."""
    with_skill = await owner_client.post(
        "/api/v1/services", json={"name": "Laser Treatment", "required_skills_json": ["Laser"]}
    )
    without = await owner_client.post("/api/v1/services", json={"name": "Consult"})
    assert with_skill.status_code == 201, with_skill.text
    assert with_skill.json()["required_skills_json"] == ["laser"]
    assert without.json()["required_skills_json"] == []


async def test_owner_edits_provider_skills(owner_client: AsyncClient, clinic: Clinic) -> None:
    """GET /providers lists each doctor's skills; PUT Dr. Amy's skills to
    ["Dry_Eye", "comprehensive_exam"] saves them cleaned, and the list shows it."""
    providers = {p["name"]: p for p in (await owner_client.get("/api/v1/providers")).json()}
    assert providers["Dr. Wong"]["skills"] == ["comprehensive_exam", "dry_eye"]

    resp = await owner_client.put(
        f"/api/v1/providers/{clinic.amy_id}/skills",
        json={"skills": ["Dry_Eye", "comprehensive_exam"]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == ["dry_eye", "comprehensive_exam"]

    providers = {p["name"]: p for p in (await owner_client.get("/api/v1/providers")).json()}
    assert providers["Dr. Amy"]["skills"] == ["dry_eye", "comprehensive_exam"]


async def test_provider_skills_of_another_business_are_not_editable(
    db: AsyncSession, owner_client: AsyncClient
) -> None:
    """The clinic owner PUTting skills on another business's provider gets 404,
    and that provider's skills are unchanged."""
    db.add(
        Business(
            id=OTHER_BUSINESS_ID,
            name="Other Shop",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
        )
    )
    outsider = Provider(
        id=uuid.uuid4(), business_id=OTHER_BUSINESS_ID, name="Carlos", skills_json=["ac"]
    )
    db.add(outsider)
    await db.flush()

    resp = await owner_client.put(f"/api/v1/providers/{outsider.id}/skills", json={"skills": []})
    assert resp.status_code == 404
    await db.refresh(outsider)
    assert outsider.skills_json == ["ac"]
