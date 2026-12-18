"""Tests for scripts/onboard_business.py — spec-driven business onboarding.

Covers:
  - BusinessSpec validation: booking-mode rules, hours, prices, duplicates, typos
  - derived ids and weekly slots
  - checked-in specs: all load, unique ids, no collision with seed.py, bookable
  - clean_page_text / page_html_to_text / fetch_website_page
  - seed_business_records: calendar + booking_link businesses, idempotent re-run,
    preserved Vapi keys and owner-saved booking link, fact-sheet replacement,
    reporting of services the spec doesn't list
  - seed_website_pages: skip existing, refresh
  - index_pending_sources: one retry, then report the failure
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import time
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import scripts.seed as base_seed
from app.models import (
    Business,
    KnowledgeSource,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    User,
)
from scripts.onboard_business import (
    BusinessSpec,
    all_spec_paths,
    clean_page_text,
    fetch_website_page,
    index_pending_sources,
    load_spec,
    page_html_to_text,
    seed_business_records,
    seed_website_pages,
)

SPECS = {path.stem: load_spec(path) for path in all_spec_paths()}
CLUBHOUSE = SPECS["clubhouse_golf"]
SUNRISE_DENTAL = SPECS["sunrise_dental"]
SAM_INCOME_TAX = SPECS["sam_income_tax"]


def _minimal_spec(**overrides: Any) -> dict[str, Any]:
    """A valid booking_link spec as raw TOML-shaped data; overrides replace top-level keys."""
    spec: dict[str, Any] = {
        "business_id": "22222222-2222-2222-2222-2222222222f0",
        "name": "Test Studio",
        "vertical": "golf_entertainment",
        "business_phone": "+14255550100",
        "address": "1 Main St, Redmond, WA 98052",
        "booking_mode": "booking_link",
        "booking_link_url": "https://book.example.com/test",
        "hours": {"monday": {"open": "08:00", "close": "22:00"}},
        "services": [{"name": "Bay (1 hour)", "duration_min": 60, "price_min": 55}],
        "fact_sheet": {"name": "About Test Studio", "text": "Facts."},
    }
    spec.update(overrides)
    return spec


# ── Spec validation ──────────────────────────────────────────────────────────


def test_minimal_spec_is_valid() -> None:
    spec = BusinessSpec.model_validate(_minimal_spec())
    assert spec.owner_email == "david@avansa.ai"
    assert spec.providers == []
    assert spec.website.pages == []


def test_booking_mode_defaults_to_native_calendar() -> None:
    raw = _minimal_spec(booking_link_url=None, providers=[{"name": "Dr. Test"}])
    del raw["booking_mode"]
    assert BusinessSpec.model_validate(raw).booking_mode == "calendar"


def test_default_calendar_mode_still_needs_a_provider() -> None:
    raw = _minimal_spec(booking_link_url=None)
    del raw["booking_mode"]
    with pytest.raises(ValidationError, match="needs at least one provider"):
        BusinessSpec.model_validate(raw)


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"booking_mode": "sometimes"}, "booking_mode must be one of"),
        ({"booking_link_url": None}, "needs an https:// booking_link_url"),
        ({"booking_link_url": "http://book.example.com"}, "needs an https:// booking_link_url"),
        ({"booking_mode": "none"}, "only used in booking_link mode"),
        ({"booking_mode": "calendar", "booking_link_url": None}, "needs at least one provider"),
        ({"hours": {}}, "at least one open day"),
        ({"hours": {"funday": {"open": "08:00", "close": "09:00"}}}, "unknown weekday"),
        ({"hours": {"monday": {"open": "18:00", "close": "08:00"}}}, "must be after open"),
        ({"hours": {"monday": {"open": "8am", "close": "22:00"}}}, "pattern"),
        ({"services": []}, "at least 1 item"),
        (
            {"services": [{"name": "Bay", "duration_min": 60, "price_min": 90, "price_max": 50}]},
            "price_max is below price_min",
        ),
        ({"services": [{"name": "Bay", "duration_min": 60, "price_max": 50}]}, "needs a price_min"),
        (
            {"services": [{"name": "Bay", "duration_min": 60, "price_note": ""}]},
            "at least 1 character",
        ),
        (
            {"services": [{"name": "Bay", "duration_min": 60, "price_note": "one\ntwo"}]},
            "should match pattern",
        ),
        ({"services": [{"name": "Bay", "duration_min": 0}]}, "greater than 0"),
        (
            {
                "services": [
                    {"name": "Bay", "duration_min": 60},
                    {"name": "Bay", "duration_min": 30},
                ]
            },
            "duplicate service",
        ),
        ({"business_phone": "(425) 555-0100"}, "pattern"),
        ({"bookng_mode": "none"}, "Extra inputs are not permitted"),
    ],
    ids=[
        "unknown-booking-mode",
        "link-mode-without-url",
        "link-mode-http-url",
        "url-outside-link-mode",
        "calendar-without-providers",
        "no-open-days",
        "unknown-weekday",
        "closes-before-opening",
        "non-24h-time",
        "empty-catalog",
        "inverted-price-range",
        "price-max-without-min",
        "blank-price-note",
        "two-line-price-note",
        "zero-duration",
        "duplicate-service",
        "display-formatted-phone",
        "typo-key",
    ],
)
def test_invalid_spec_is_rejected(overrides: dict[str, Any], error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        BusinessSpec.model_validate(_minimal_spec(**overrides))


def test_weekly_slots_are_monday_first_regardless_of_spec_order() -> None:
    spec = BusinessSpec.model_validate(
        _minimal_spec(
            hours={
                "sunday": {"open": "10:00", "close": "16:00"},
                "monday": {"open": "08:30", "close": "18:00"},
            }
        )
    )
    assert spec.weekly_slots == [(0, time(8, 30), time(18, 0)), (6, time(10, 0), time(16, 0))]


def test_derived_ids_are_stable_and_distinct() -> None:
    first = BusinessSpec.model_validate(_minimal_spec())
    second = BusinessSpec.model_validate(_minimal_spec())
    service = first.services[0]

    assert first.service_id(service) == second.service_id(second.services[0])
    assert first.resolved_owner_user_id == second.resolved_owner_user_id
    assert first.service_id(service) != first.resolved_owner_user_id

    other_business = BusinessSpec.model_validate(
        _minimal_spec(business_id="22222222-2222-2222-2222-2222222222f1")
    )
    assert other_business.service_id(other_business.services[0]) != first.service_id(service)


# ── Checked-in specs ─────────────────────────────────────────────────────────


def test_every_checked_in_spec_loads() -> None:
    assert set(SPECS) >= {"pnw_golf", "sunrise_dental", "sam_income_tax", "clubhouse_golf"}


def _all_spec_ids() -> list[UUID]:
    ids: list[UUID] = []
    for spec in SPECS.values():
        ids += [spec.business_id, spec.resolved_owner_user_id]
        ids += [spec.provider_id(provider) for provider in spec.providers]
        ids += [spec.service_id(service) for service in spec.services]
    return ids


def test_spec_ids_are_unique() -> None:
    ids = _all_spec_ids()
    assert len(ids) == len(set(ids))


def test_spec_ids_do_not_collide_with_base_seed() -> None:
    base_seed_ids = {value for value in vars(base_seed).values() if isinstance(value, UUID)}
    assert base_seed_ids.isdisjoint(_all_spec_ids())


def test_sam_income_tax_pages_stay_http() -> None:
    # The site has no TLS; https URLs fail to connect.
    assert all(
        url.startswith("http://www.samincometax.com/") for url in SAM_INCOME_TAX.website.pages
    )


@pytest.mark.parametrize("spec", SPECS.values(), ids=list(SPECS))
def test_every_service_fits_the_longest_opening_window(spec: BusinessSpec) -> None:
    longest_window_min = max(
        (closes.hour * 60 + closes.minute) - (opens.hour * 60 + opens.minute)
        for _, opens, closes in spec.weekly_slots
    )
    for service in spec.services:
        assert service.duration_min <= longest_window_min, service.name


def test_clubhouse_uses_its_trackman_booking_link() -> None:
    assert CLUBHOUSE.booking_mode == "booking_link"
    assert CLUBHOUSE.booking_link_url == (
        "https://booking.trackmangolf.com/venues/the-clubhouse-golf-studio/booking"
    )
    # Only their own domain gets indexed.
    assert all(
        url.startswith("https://theclubhousegolfstudiowa.com/") for url in CLUBHOUSE.website.pages
    )


# ── clean_page_text ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""),
        (
            "No tokens here. [Book Now] is a link label.",
            "No tokens here. [Book Now] is a link label.",
        ),
        (
            "Call [practice_name] in [city] at [phone].",
            "Call Sunrise Dental of Bellevue in Bellevue at 425-450-9500.",
        ),
        # Phrase fix must win over bare-token fixes, even across a line break.
        (
            "our team - Dr. [doctor_name] and\nassociates - provides care",
            "our team - Dr. Edward Im and associates - provides care",
        ),
        ("Ready to meet [dr_type5]? Call us.", "Ready to meet our dentists? Call us."),
        ("How long [dr_last5] veneers last", "How long veneers last"),
        (
            "Patients in [city], [state] and [city], [st].",
            "Patients in Bellevue, Washington and Bellevue, WA.",
        ),
    ],
    ids=[
        "empty",
        "no-tokens",
        "contact-line",
        "doctor-phrase",
        "dr-type",
        "dr-last",
        "state-vs-st",
    ],
)
def test_clean_page_text_sunrise_fixes(raw: str, expected: str) -> None:
    fixes = SUNRISE_DENTAL.website.token_fixes
    assert clean_page_text(raw, fixes, "https://example.com") == expected


def test_clean_page_text_raises_on_unhandled_token() -> None:
    with pytest.raises(ValueError, match=r"\[office_manager\]"):
        clean_page_text(
            "Ask [office_manager] for help", SUNRISE_DENTAL.website.token_fixes, "https://x.test/a"
        )


def test_clean_page_text_without_fixes_flags_any_token() -> None:
    with pytest.raises(ValueError, match=r"\[phone\]"):
        clean_page_text("Call [phone]", [], "https://x.test/a")


# ── page_html_to_text / fetch_website_page ───────────────────────────────────

_CHROME_HTML = """
<html><head><title>Tax Planning | Sam</title><script>var x = 1;</script></head>
<body>
  <header>HEADER-CHROME</header>
  <nav><ul><li>NAV-MENU-ITEM</li></ul></nav>
  <main><h1>Tax Planning</h1><p>Planning is the key to reducing tax.</p></main>
  <div id="sidebar">SIDEBAR-FORM</div>
  <form>FORM-FIELD</form>
  <footer>FOOTER-CHROME</footer>
</body></html>
"""


def test_page_html_to_text_strips_chrome_and_keeps_content() -> None:
    title, text = page_html_to_text(_CHROME_HTML, ["#sidebar"])

    assert title == "Tax Planning | Sam"
    assert "Planning is the key to reducing tax." in text
    for chrome in ("HEADER-CHROME", "NAV-MENU-ITEM", "SIDEBAR-FORM", "FORM-FIELD", "FOOTER-CHROME"):
        assert chrome not in text


def test_page_html_to_text_keeps_unlisted_site_selectors() -> None:
    _, text = page_html_to_text(_CHROME_HTML, [])
    assert "SIDEBAR-FORM" in text


def _patch_fetch(html: str):
    return patch("scripts.onboard_business._fetch_raw_html", new=AsyncMock(return_value=html))


async def test_fetch_website_page_names_page_by_heading_when_configured() -> None:
    with _patch_fetch(_CHROME_HTML):
        title, text = await fetch_website_page(
            SAM_INCOME_TAX, "http://www.samincometax.com/taxplanning.php"
        )

    assert title == "Sam Income Tax — Tax Planning"
    assert "Planning is the key" in text


async def test_fetch_website_page_uses_html_title_by_default() -> None:
    with _patch_fetch(_CHROME_HTML):
        title, _ = await fetch_website_page(CLUBHOUSE, "https://theclubhousegolfstudiowa.com/")

    assert title == "Tax Planning | Sam"


async def test_fetch_website_page_raises_on_empty_page() -> None:
    with _patch_fetch("<html><body><nav>only a menu</nav></body></html>"):
        with pytest.raises(ValueError, match="No text extracted"):
            await fetch_website_page(CLUBHOUSE, "https://theclubhousegolfstudiowa.com/")


# ── seed_business_records ────────────────────────────────────────────────────


async def _sources(db: AsyncSession, business_id: UUID, source_type: str) -> list[KnowledgeSource]:
    return list(
        (
            await db.execute(
                select(KnowledgeSource).where(
                    KnowledgeSource.business_id == business_id,
                    KnowledgeSource.source_type == source_type,
                )
            )
        ).scalars()
    )


async def test_seed_creates_calendar_business_with_providers(db: AsyncSession) -> None:
    await seed_business_records(db, SUNRISE_DENTAL)
    await db.commit()

    business = await db.get(Business, SUNRISE_DENTAL.business_id)
    assert business is not None
    assert business.settings_json["booking_mode"] == "calendar"
    assert business.settings_json["hours"]["tuesday"] == {"open": "08:00", "close": "18:00"}
    assert "sunday" not in business.settings_json["hours"]

    owner = await db.get(User, SUNRISE_DENTAL.resolved_owner_user_id)
    assert owner is not None
    assert (owner.email, owner.role, owner.platform_admin) == ("david@avansa.ai", "owner", False)

    provider_names = set(
        (
            await db.execute(select(Provider.name).where(Provider.business_id == business.id))
        ).scalars()
    )
    assert provider_names == {"Dr. Edward Im", "Dr. Gina Gu"}

    first_provider_id = SUNRISE_DENTAL.provider_id(SUNRISE_DENTAL.providers[0])
    availability_rows = (
        (
            await db.execute(
                select(ProviderAvailability).where(
                    ProviderAvailability.provider_id == first_provider_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(availability_rows) == len(SUNRISE_DENTAL.weekly_slots)


async def test_seed_creates_booking_link_business_without_providers(db: AsyncSession) -> None:
    await seed_business_records(db, CLUBHOUSE)
    await db.commit()

    business = await db.get(Business, CLUBHOUSE.business_id)
    assert business is not None
    assert business.settings_json["booking_mode"] == "booking_link"
    assert business.settings_json["booking_link_url"] == CLUBHOUSE.booking_link_url
    assert business.settings_json["description"] == CLUBHOUSE.description
    assert len(business.settings_json["hours"]) == 7

    provider_count = len(
        (await db.execute(select(Provider.id).where(Provider.business_id == business.id))).all()
    )
    assert provider_count == 0

    bay = await db.get(ServiceCatalogItem, CLUBHOUSE.service_id(CLUBHOUSE.services[0]))
    assert bay is not None
    assert (bay.price_range_min, bay.price_range_max) == (55, None)


async def test_seed_rerun_is_idempotent_and_keeps_keys_set_elsewhere(db: AsyncSession) -> None:
    await seed_business_records(db, SAM_INCOME_TAX)
    await db.commit()

    business = await db.get(Business, SAM_INCOME_TAX.business_id)
    business.settings_json = {
        **business.settings_json,
        "vapi_assistant_id": "asst_123",
        "vapi_phone_number": "+12065550100",
        "vapi_phone_number_id": "pn_123",
        # Saved by the owner in Settings; the spec (calendar mode) doesn't set one.
        "booking_link_url": "https://owner.example.com/book",
    }
    await db.commit()

    extra_services = await seed_business_records(db, SAM_INCOME_TAX)
    await db.commit()
    await db.refresh(business)

    assert extra_services == []
    assert business.settings_json["vapi_assistant_id"] == "asst_123"
    assert business.settings_json["vapi_phone_number_id"] == "pn_123"
    assert business.settings_json["booking_link_url"] == "https://owner.example.com/book"

    service_count = len(
        (
            await db.execute(
                select(ServiceCatalogItem.id).where(ServiceCatalogItem.business_id == business.id)
            )
        ).all()
    )
    assert service_count == len(SAM_INCOME_TAX.services)
    assert len(await _sources(db, business.id, "text")) == 1


async def test_seed_sets_spec_required_skills_and_keeps_owner_choices(
    db: AsyncSession,
) -> None:
    """A spec service with required_skills ["Dry Eye"] is stored as ["dry_eye"].
    A spec service without the key leaves skills an owner later picked in
    Settings alone when the spec is re-run."""
    spec = BusinessSpec.model_validate(
        _minimal_spec(
            services=[
                {"name": "Dry Eye Treatment", "duration_min": 60, "required_skills": ["Dry Eye"]},
                {"name": "Eye Exam", "duration_min": 60},
            ]
        )
    )
    await seed_business_records(db, spec)
    await db.commit()
    dry_eye = await db.get(ServiceCatalogItem, spec.service_id(spec.services[0]))
    exam = await db.get(ServiceCatalogItem, spec.service_id(spec.services[1]))
    assert dry_eye.required_skills_json == ["dry_eye"]
    assert exam.required_skills_json == []

    exam.required_skills_json = ["glaucoma"]  # the owner's choice in Settings
    await db.commit()
    await seed_business_records(db, spec)
    await db.commit()
    await db.refresh(exam)
    assert exam.required_skills_json == ["glaucoma"]


async def test_seed_sets_spec_price_note_and_keeps_the_owners(db: AsyncSession) -> None:
    """A spec service's price_note is saved. A service whose spec has none keeps the note
    the owner later wrote in Settings when the spec is re-run."""
    spec = BusinessSpec.model_validate(
        _minimal_spec(
            services=[
                {"name": "Repair", "duration_min": 90, "price_min": 129, "price_note": "visit fee"},
                {"name": "Tune-Up", "duration_min": 60},
            ]
        )
    )
    await seed_business_records(db, spec)
    await db.commit()
    repair = await db.get(ServiceCatalogItem, spec.service_id(spec.services[0]))
    tune_up = await db.get(ServiceCatalogItem, spec.service_id(spec.services[1]))
    assert (repair.price_note, tune_up.price_note) == ("visit fee", None)

    tune_up.price_note = "filters extra"  # the owner's words in Settings
    await db.commit()
    await seed_business_records(db, spec)
    await db.commit()
    await db.refresh(tune_up)
    assert tune_up.price_note == "filters extra"


async def test_seed_replaces_changed_fact_sheet(db: AsyncSession) -> None:
    await seed_business_records(db, SAM_INCOME_TAX)
    await db.commit()

    (stale,) = await _sources(db, SAM_INCOME_TAX.business_id, "text")
    stale.content = "Outdated hours: closed Sundays."
    stale.status = "indexed"
    await db.commit()

    await seed_business_records(db, SAM_INCOME_TAX)
    await db.commit()

    (fact_sheet,) = await _sources(db, SAM_INCOME_TAX.business_id, "text")
    assert fact_sheet.content == SAM_INCOME_TAX.fact_sheet.text
    assert fact_sheet.status == "pending"


async def test_seed_reports_but_keeps_services_missing_from_spec(db: AsyncSession) -> None:
    await seed_business_records(db, CLUBHOUSE)
    db.add(
        ServiceCatalogItem(
            business_id=CLUBHOUSE.business_id,
            name="Owner-added Lesson",
            duration_min=30,
            intake_schema_json={},
            resources_required_json=[],
        )
    )
    await db.commit()

    extra_services = await seed_business_records(db, CLUBHOUSE)
    await db.commit()

    assert extra_services == ["Owner-added Lesson"]
    names = set(
        (
            await db.execute(
                select(ServiceCatalogItem.name).where(
                    ServiceCatalogItem.business_id == CLUBHOUSE.business_id
                )
            )
        ).scalars()
    )
    assert "Owner-added Lesson" in names


# ── seed_website_pages ───────────────────────────────────────────────────────


async def test_seed_website_pages_skips_existing_and_refresh_refetches(db: AsyncSession) -> None:
    await seed_business_records(db, CLUBHOUSE)
    page_html = "<html><head><title>Page</title></head><body><p>Bay info.</p></body></html>"

    with _patch_fetch(page_html) as fetch:
        assert await seed_website_pages(db, CLUBHOUSE, refresh=False) == len(
            CLUBHOUSE.website.pages
        )
        assert await seed_website_pages(db, CLUBHOUSE, refresh=False) == 0
        assert await seed_website_pages(db, CLUBHOUSE, refresh=True) == len(CLUBHOUSE.website.pages)
    await db.commit()

    assert fetch.await_count == 2 * len(CLUBHOUSE.website.pages)
    url_sources = await _sources(db, CLUBHOUSE.business_id, "url")
    assert sorted(source.source_uri for source in url_sources) == sorted(CLUBHOUSE.website.pages)


# ── index_pending_sources ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("failures_before_success", "expected_failed"),
    [(0, []), (1, []), (2, ["About Test Studio"])],
    ids=["first-try", "retry-succeeds", "fails-twice"],
)
async def test_index_pending_sources_retries_once(
    db: AsyncSession, failures_before_success: int, expected_failed: list[str]
) -> None:
    spec = BusinessSpec.model_validate(_minimal_spec())
    await seed_business_records(db, spec)
    await db.commit()

    @asynccontextmanager
    async def fake_session_factory():
        yield db

    attempts: list[UUID] = []

    async def flaky_ingest(source_id: UUID, session: AsyncSession) -> None:
        attempts.append(source_id)
        if len(attempts) <= failures_before_success:
            raise ConnectionError("pooler dropped the connection")

    with (
        patch("scripts.onboard_business.AsyncSessionLocal", new=fake_session_factory),
        patch("scripts.onboard_business.ingest_source", new=flaky_ingest),
        patch("scripts.onboard_business.asyncio.sleep", new=AsyncMock()) as retry_pause,
    ):
        failed = await index_pending_sources([spec.business_id])

    assert failed == expected_failed
    assert len(attempts) == min(failures_before_success + 1, 2)
    assert retry_pause.await_count == (1 if failures_before_success else 0)
