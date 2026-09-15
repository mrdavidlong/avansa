"""Tests for scripts/seed_prospects.py — the prospect demo business seed.

Covers:
  - business_hours_from_slots: slots → settings_json.hours shape
  - clean_page_text: template-token fixes, ordering, loud failure on leftovers
  - page_html_to_text: chrome stripping keeps content and title
  - fetch_website_page: empty pages fail, heading-based page names
  - prospect definitions: unique ids, no collision with seed.py, http-only Sam site
  - seed_prospect_records: calendar mode, owner membership, idempotent re-run,
    preserved Vapi keys, fact-sheet replacement
"""

from __future__ import annotations

from datetime import time
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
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
from scripts.seed_prospects import (
    PROSPECTS,
    SAM_INCOME_TAX,
    SUNRISE_DENTAL,
    business_hours_from_slots,
    clean_page_text,
    fetch_website_page,
    page_html_to_text,
    seed_prospect_records,
)

# ── business_hours_from_slots ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("slots", "expected"),
    [
        ([], {}),
        ([(6, time(10, 0), time(16, 0))], {"sunday": {"open": "10:00", "close": "16:00"}}),
        (
            [(0, time(8, 0), time(18, 0)), (1, time(8, 30), time(20, 0))],
            {
                "monday": {"open": "08:00", "close": "18:00"},
                "tuesday": {"open": "08:30", "close": "20:00"},
            },
        ),
    ],
    ids=["empty", "single-sunday", "two-days"],
)
def test_business_hours_from_slots(slots, expected) -> None:
    assert business_hours_from_slots(slots) == expected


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
    assert clean_page_text(raw, SUNRISE_DENTAL.token_fixes, "https://example.com") == expected


def test_clean_page_text_raises_on_unhandled_token() -> None:
    with pytest.raises(ValueError, match=r"\[office_manager\]"):
        clean_page_text(
            "Ask [office_manager] for help", SUNRISE_DENTAL.token_fixes, "https://x.test/a"
        )


def test_clean_page_text_without_fixes_flags_any_token() -> None:
    with pytest.raises(ValueError, match=r"\[phone\]"):
        clean_page_text("Call [phone]", [], "https://x.test/a")


# ── page_html_to_text ────────────────────────────────────────────────────────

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
    title, text = page_html_to_text(_CHROME_HTML, ("#sidebar",))

    assert title == "Tax Planning | Sam"
    assert "Planning is the key to reducing tax." in text
    for chrome in ("HEADER-CHROME", "NAV-MENU-ITEM", "SIDEBAR-FORM", "FORM-FIELD", "FOOTER-CHROME"):
        assert chrome not in text


def test_page_html_to_text_keeps_unlisted_site_selectors() -> None:
    _, text = page_html_to_text(_CHROME_HTML, ())
    assert "SIDEBAR-FORM" in text


# ── fetch_website_page ───────────────────────────────────────────────────────


async def test_fetch_website_page_names_page_by_heading_when_configured() -> None:
    with patch("scripts.seed_prospects._fetch_raw_html", new=AsyncMock(return_value=_CHROME_HTML)):
        title, text = await fetch_website_page(
            SAM_INCOME_TAX, "http://www.samincometax.com/taxplanning.php"
        )

    assert title == "Sam Income Tax — Tax Planning"
    assert "Planning is the key" in text


async def test_fetch_website_page_uses_html_title_by_default() -> None:
    with patch("scripts.seed_prospects._fetch_raw_html", new=AsyncMock(return_value=_CHROME_HTML)):
        title, _ = await fetch_website_page(
            SUNRISE_DENTAL, "https://www.sunrisedentalbellevue.com/"
        )

    assert title == "Tax Planning | Sam"


async def test_fetch_website_page_raises_on_empty_page() -> None:
    empty_html = "<html><body><nav>only a menu</nav></body></html>"
    with patch("scripts.seed_prospects._fetch_raw_html", new=AsyncMock(return_value=empty_html)):
        with pytest.raises(ValueError, match="No text extracted"):
            await fetch_website_page(SUNRISE_DENTAL, "https://www.sunrisedentalbellevue.com/")


# ── Prospect definitions ─────────────────────────────────────────────────────


def _all_prospect_ids() -> list[UUID]:
    ids: list[UUID] = []
    for prospect in PROSPECTS:
        ids += [prospect.business_id, prospect.owner_user_id]
        ids += [provider.id for provider in prospect.providers]
        ids += [service.id for service in prospect.services]
    return ids


def test_prospect_ids_are_unique() -> None:
    ids = _all_prospect_ids()
    assert len(ids) == len(set(ids))


def test_prospect_ids_do_not_collide_with_base_seed() -> None:
    base_seed_ids = {value for value in vars(base_seed).values() if isinstance(value, UUID)}
    assert base_seed_ids.isdisjoint(_all_prospect_ids())


def test_sam_income_tax_pages_stay_http() -> None:
    # The site has no TLS; https URLs fail to connect.
    assert all(
        url.startswith("http://www.samincometax.com/") for url in SAM_INCOME_TAX.website_pages
    )


@pytest.mark.parametrize("prospect", PROSPECTS, ids=lambda prospect: prospect.name)
def test_prospect_schedule_is_bookable(prospect) -> None:
    weekdays = [weekday for weekday, _, _ in prospect.weekly_slots]
    assert len(weekdays) == len(set(weekdays)), "at most one window per day"
    longest_window_min = max(
        (closes.hour * 60 + closes.minute) - (opens.hour * 60 + opens.minute)
        for _, opens, closes in prospect.weekly_slots
    )
    for service in prospect.services:
        assert service.duration_min <= longest_window_min, service.name


# ── seed_prospect_records ────────────────────────────────────────────────────


async def test_seed_prospect_records_creates_calendar_business(db: AsyncSession) -> None:
    await seed_prospect_records(db, SUNRISE_DENTAL)
    await db.commit()

    business = await db.get(Business, SUNRISE_DENTAL.business_id)
    assert business is not None
    assert business.settings_json["booking_mode"] == "calendar"
    assert business.settings_json["hours"]["tuesday"] == {"open": "08:00", "close": "18:00"}
    assert "sunday" not in business.settings_json["hours"]

    owner = await db.get(User, SUNRISE_DENTAL.owner_user_id)
    assert owner is not None
    assert (owner.email, owner.role, owner.platform_admin) == ("david@avansa.ai", "owner", False)

    provider_names = set(
        (
            await db.execute(select(Provider.name).where(Provider.business_id == business.id))
        ).scalars()
    )
    assert provider_names == {"Dr. Edward Im", "Dr. Gina Gu"}

    availability_rows = (
        (
            await db.execute(
                select(ProviderAvailability).where(
                    ProviderAvailability.provider_id == SUNRISE_DENTAL.providers[0].id
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(availability_rows) == len(SUNRISE_DENTAL.weekly_slots)


async def test_seed_prospect_records_rerun_is_idempotent_and_keeps_vapi_keys(
    db: AsyncSession,
) -> None:
    await seed_prospect_records(db, SAM_INCOME_TAX)
    await db.commit()

    business = await db.get(Business, SAM_INCOME_TAX.business_id)
    business.settings_json = {
        **business.settings_json,
        "vapi_assistant_id": "asst_123",
        "vapi_phone_number": "+12065550100",
        "vapi_phone_number_id": "pn_123",
    }
    await db.commit()

    await seed_prospect_records(db, SAM_INCOME_TAX)
    await db.commit()
    await db.refresh(business)

    assert business.settings_json["vapi_assistant_id"] == "asst_123"
    assert business.settings_json["vapi_phone_number_id"] == "pn_123"

    service_count = len(
        (
            await db.execute(
                select(ServiceCatalogItem.id).where(ServiceCatalogItem.business_id == business.id)
            )
        ).all()
    )
    assert service_count == len(SAM_INCOME_TAX.services)

    fact_sheets = (
        (
            await db.execute(
                select(KnowledgeSource).where(
                    KnowledgeSource.business_id == business.id,
                    KnowledgeSource.source_type == "text",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(fact_sheets) == 1


async def test_seed_prospect_records_replaces_changed_fact_sheet(db: AsyncSession) -> None:
    await seed_prospect_records(db, SAM_INCOME_TAX)
    await db.commit()

    stale = (
        await db.execute(
            select(KnowledgeSource).where(KnowledgeSource.business_id == SAM_INCOME_TAX.business_id)
        )
    ).scalar_one()
    stale.content = "Outdated hours: closed Sundays."
    stale.status = "indexed"
    await db.commit()

    await seed_prospect_records(db, SAM_INCOME_TAX)
    await db.commit()

    fact_sheets = (
        (
            await db.execute(
                select(KnowledgeSource).where(
                    KnowledgeSource.business_id == SAM_INCOME_TAX.business_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(fact_sheets) == 1
    assert fact_sheets[0].content == SAM_INCOME_TAX.fact_sheet
    assert fact_sheets[0].status == "pending"
