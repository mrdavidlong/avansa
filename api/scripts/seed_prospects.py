"""Seed the prospect demo businesses: PNW Golf Centers, Sunrise Dental, Sam Income Tax.

Each prospect gets a business in native-calendar booking mode (no Google
Calendar), a small provider roster with weekly availability, a service catalog
drawn from their public website, a hand-written fact sheet, and a knowledge
base built from a curated list of their own website pages. ``david@avansa.ai``
is added as an owner of every prospect so one login can switch between them.

This is separate from ``seed.py`` on purpose: it is safe to run against prod
because it only touches the prospect businesses (fixed UUIDs below) and only
indexes knowledge sources that belong to them.

Idempotent — re-running converges business/provider/service rows and skips
website pages that are already in the knowledge base. Pass
``--refresh-knowledge`` to delete and re-fetch the website pages (e.g. when a
prospect has updated their site right before a meeting).

Usage::

    cd api
    uv run python scripts/seed_prospects.py                       # dev DB (.env)
    set -a; . ./.env.prod; set +a; uv run python scripts/seed_prospects.py   # prod

Then give each business a voice line::

    uv run python scripts/provision_phones.py --business-id <id> --area-code 425
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from dataclasses import dataclass, field
from datetime import time
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from bs4 import BeautifulSoup
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

# Run as `python scripts/seed_prospects.py` or import as `scripts.seed_prospects`
# (tests) — either way the sibling seed.py helpers must be importable.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from seed import (  # noqa: E402
    ensure_default_agents,
    ensure_provider_availability,
    upsert,
    upsert_demo_user,
)

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    Business,
    KnowledgeSource,
    Provider,
    ServiceCatalogItem,
    default_business_settings,
)
from app.services.knowledge_ingestion import (  # noqa: E402
    _fetch_raw_html,
    _parse_html,
    ingest_source,
)

# The Avansa staff login that owns every prospect demo.
DEMO_OWNER_EMAIL = "david@avansa.ai"

WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

# Page chrome stripped before converting a page to text. Menus, headers and
# footers repeat on every page, so indexing them buries the real content in
# duplicate chunks (Sam Income Tax pages are ~28KB of menu around ~2KB of copy).
COMMON_STRIP_SELECTORS = ("nav", "header", "footer", "script", "style", "noscript", "form")

# A markdown heading line in parsed page text, e.g. "## Tax Planning".
HEADING_PATTERN = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.MULTILINE)

# A template token a site builder forgot to fill in, e.g. "[practice_name]".
UNFILLED_TOKEN_PATTERN = re.compile(r"\[[a-z][a-z0-9_]*\]")

# A weekly availability window: (weekday 0=Mon..6=Sun, opens, closes).
WeeklySlot = tuple[int, time, time]


@dataclass(frozen=True)
class ProviderSeed:
    """One bookable person at a prospect business."""

    id: UUID
    name: str
    skills: list[str]  # service tags this provider performs, e.g. "club_fitting"


@dataclass(frozen=True)
class ServiceSeed:
    """One entry in a prospect's service catalog."""

    id: UUID
    name: str
    duration_min: int
    price_min: Decimal | None  # None when the business doesn't publish prices
    price_max: Decimal | None
    intake_questions: list[str]  # intake field keys the agent should collect
    resources: list[str]  # resource roles required, e.g. "dentist"


@dataclass(frozen=True)
class ProspectSeed:
    """Everything needed to stand up one prospect demo business."""

    business_id: UUID
    owner_user_id: UUID  # the david@avansa.ai membership row for this business
    name: str
    vertical: str
    business_phone: str  # the prospect's real public number, E.164
    address: str
    service_area_radius_miles: int
    weekly_slots: list[WeeklySlot]  # opening hours; also every provider's availability
    providers: list[ProviderSeed]
    services: list[ServiceSeed]
    fact_sheet_name: str
    fact_sheet: str  # curated facts the agent should always get right
    website_pages: list[str]  # exact page URLs to index into the knowledge base
    # Site-specific CSS selectors to strip in addition to COMMON_STRIP_SELECTORS.
    extra_strip_selectors: tuple[str, ...] = ()
    # Ordered (regex pattern, replacement) fixes for unfilled template tokens.
    token_fixes: list[tuple[str, str]] = field(default_factory=list)
    # Name pages by their first heading instead of <title>, for sites that use
    # one <title> on every page (the knowledge list would be indistinguishable).
    name_pages_by_heading: bool = False


def business_hours_from_slots(weekly_slots: list[WeeklySlot]) -> dict[str, dict[str, str]]:
    """Convert weekly slots into the ``settings_json.hours`` shape.

    Args:
        weekly_slots: (weekday 0=Mon..6=Sun, opens, closes) windows, at most one per day.

    Returns:
        ``{"monday": {"open": "08:00", "close": "18:00"}, ...}``. Days without a
        slot are omitted, which the agent config reads as closed.
    """
    return {
        WEEKDAY_NAMES[weekday]: {"open": opens.strftime("%H:%M"), "close": closes.strftime("%H:%M")}
        for weekday, opens, closes in weekly_slots
    }


def clean_page_text(
    text: str,
    token_fixes: list[tuple[str, str]],
    url: str,
) -> str:
    """Fill in a site's unfilled template tokens and reject anything left over.

    Args:
        text: Page text as produced by ``_parse_html``.
        token_fixes: Ordered (regex pattern, replacement) pairs. Order matters:
            phrase-level fixes such as "Dr. [doctor_name] and associates" must
            run before the bare-token fixes would break them apart.
        url: Source page, used only in the error message.

    Returns:
        The text with every fix applied.

    Raises:
        ValueError: if a ``[snake_case]`` token survives, so an unhandled
            placeholder never reaches the agent (it would read "call [phone]"
            to a caller).
    """
    for pattern, replacement in token_fixes:
        text = re.sub(pattern, replacement, text)
    leftovers = sorted(set(UNFILLED_TOKEN_PATTERN.findall(text)))
    if leftovers:
        raise ValueError(f"Unfilled template tokens {leftovers} remain in {url}")
    return text


def page_html_to_text(html: str, extra_strip_selectors: tuple[str, ...]) -> tuple[str, str]:
    """Strip repeated page chrome, then convert to text with the ingestion parser.

    Returns:
        (page title, text). The title comes from the unstripped page so it
        survives even though ``<head>`` scripts are removed.
    """
    title, _ = _parse_html(html)
    soup = BeautifulSoup(html, "html.parser")
    for selector in COMMON_STRIP_SELECTORS + extra_strip_selectors:
        for element in soup.select(selector):
            element.decompose()
    _, text = _parse_html(str(soup))
    return title, text


async def fetch_website_page(prospect: ProspectSeed, url: str) -> tuple[str, str]:
    """Fetch one website page and return its (title, cleaned text).

    Raises:
        httpx.HTTPStatusError: the page didn't load (e.g. a renamed URL).
        ValueError: the page produced no text or kept unfilled template tokens.
    """
    html = await _fetch_raw_html(url)
    title, text = page_html_to_text(html, prospect.extra_strip_selectors)
    if not text.strip():
        raise ValueError(f"No text extracted from {url}")
    text = clean_page_text(text, prospect.token_fixes, url)
    if prospect.name_pages_by_heading:
        heading = HEADING_PATTERN.search(text)
        if heading:
            title = f"{prospect.name} — {heading.group(1).strip('*_ ')}"
    return title or url, text


# ── Prospect definitions ─────────────────────────────────────────────────────
# Facts below come from each prospect's public website (September 2026).

_GOLF_WEEKLY_SLOTS: list[WeeklySlot] = [
    (0, time(8, 0), time(18, 0)),
    *[(weekday, time(8, 0), time(20, 0)) for weekday in range(1, 5)],
    (5, time(8, 0), time(17, 0)),
    (6, time(9, 0), time(17, 0)),
]

PNW_GOLF = ProspectSeed(
    business_id=UUID("22222222-2222-2222-2222-222222222227"),
    owner_user_id=UUID("11111111-1111-1111-1111-111111111117"),
    name="Pacific Northwest Golf Centers",
    vertical="golf_instruction",
    business_phone="+14259682477",
    address="8635 154th Avenue NE, Suite 130, Redmond, WA 98052",
    service_area_radius_miles=20,
    # Contact-page hours; the site header says M-F 8am-8pm, the contact page
    # breaks out Monday as 8am-6pm. The contact page is the more specific one.
    weekly_slots=_GOLF_WEEKLY_SLOTS,
    providers=[
        ProviderSeed(
            id=UUID("33333333-3333-3333-3333-333333333371"),
            name="Jeffrey Clay",
            skills=["golf_lessons", "junior_lessons", "club_fitting"],
        ),
        ProviderSeed(
            id=UUID("33333333-3333-3333-3333-333333333372"),
            name="Tanner Clarke",
            skills=["golf_lessons", "junior_lessons", "club_fitting", "club_building"],
        ),
    ],
    services=[
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444471"),
            name="Intro Golf Lesson (45 min)",
            duration_min=45,
            price_min=Decimal("125.00"),
            price_max=Decimal("125.00"),
            intake_questions=["skill_level", "golf_goals", "how_often_you_play"],
            resources=["instructor"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444472"),
            name="Individual Golf Lesson (45 min)",
            duration_min=45,
            price_min=Decimal("200.00"),
            price_max=Decimal("200.00"),
            intake_questions=["skill_level", "golf_goals", "area_to_work_on"],
            resources=["instructor"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444473"),
            name="Junior Golf Lesson (30 min)",
            duration_min=30,
            price_min=Decimal("120.00"),
            price_max=Decimal("120.00"),
            intake_questions=["junior_age", "skill_level", "golf_goals"],
            resources=["instructor"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444474"),
            name="Club Fitting (1 hour, one part of the bag)",
            duration_min=60,
            price_min=Decimal("100.00"),
            price_max=Decimal("100.00"),
            intake_questions=["clubs_to_fit", "current_clubs", "handicap"],
            resources=["club_fitter"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444475"),
            name="Full Bag Club Fitting (2 hours, no putter)",
            duration_min=120,
            price_min=Decimal("200.00"),
            price_max=Decimal("200.00"),
            intake_questions=["current_clubs", "handicap", "preferred_brands"],
            resources=["club_fitter"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444476"),
            name="Full Bag Club Fitting with Putter (2.5 hours)",
            duration_min=150,
            price_min=Decimal("250.00"),
            price_max=Decimal("250.00"),
            intake_questions=["current_clubs", "handicap", "preferred_brands"],
            resources=["club_fitter"],
        ),
    ],
    fact_sheet_name="About Pacific Northwest Golf Centers — Instructors, Hours & Booking",
    fact_sheet=(
        "Pacific Northwest Golf Centers (PNW Golf Centers) is an indoor golf instruction, "
        "practice, and club fitting center serving Redmond, Bellevue, and the greater Seattle "
        "area. Proud members of the PGA of America. It is the only public facility in the "
        "Pacific Northwest where anyone can practice on PGA Tour-level TrackMan 4 simulators.\n"
        "Address: 8635 154th Avenue NE, Suite 130, Redmond, WA 98052. Phone: 425-968-2477.\n"
        "Hours: Monday 8am-6pm, Tuesday-Friday 8am-8pm, Saturday 8am-5pm, Sunday 9am-5pm.\n\n"
        "Instructors you can book through this line:\n"
        "- Jeffrey (Jeff) Clay — Owner, Class A PGA Instructor, Master Club Fitter. 20+ years "
        "teaching; former Head Professional at TPC Snoqualmie Ridge.\n"
        "- Tanner Clarke — PGA Director of Instruction, Master Club Fitter & Builder. Has "
        "taught over 20,000 lessons, works with golfers of all ages including junior "
        "tournament players.\n"
        "Other team members (Peter Birkner, Kyle Guthrie, Evan Rodeberg, Joanne Foreman, and "
        "physical therapist Matt Sato) can be requested — take a message and the team will "
        "follow up.\n\n"
        "Lesson rates with Jeff or Tanner: Intro lesson (45 min) $125; individual lesson "
        "(45 min) $200; 3-lesson package $540; 5-lesson package $800; 10-lesson package $1,400; "
        "junior lesson (30 min) $120. Every lesson uses TrackMan 4 and video, and swing data is "
        "saved to the student's free TrackMan account.\n"
        "Club fitting: $100 for 1 hour (one part of the bag), $200 for 2 hours (whole bag, no "
        "putter), $250 for 2.5 hours (whole bag with putter). Part or all of the fitting fee is "
        "credited toward clubs bought through PNW Golf Centers (50% under $750, 100% over $750).\n"
        "Practice: $25 for 30 minutes, $40 for 1 hour, $350 for a 10-hour package. Monthly "
        "memberships run $375-$600 with a 3-month minimum."
    ),
    website_pages=[
        "https://pnwgolfcenters.com/",
        "https://pnwgolfcenters.com/our-team-culture/",
        "https://pnwgolfcenters.com/rates/",
        "https://pnwgolfcenters.com/golf-lessons/",
        "https://pnwgolfcenters.com/club-fitting/",
        "https://pnwgolfcenters.com/club-building-repair/",
        "https://pnwgolfcenters.com/golf-simulator-installation/",
        "https://pnwgolfcenters.com/technology/",
        "https://pnwgolfcenters.com/corporate-events/",
        "https://pnwgolfcenters.com/gift-cards/",
        "https://pnwgolfcenters.com/contact/",
    ],
)

_SUNRISE_WEEKLY_SLOTS: list[WeeklySlot] = [
    (0, time(9, 0), time(17, 0)),
    *[(weekday, time(8, 0), time(18, 0)) for weekday in range(1, 4)],
    (4, time(8, 0), time(17, 0)),
    (5, time(9, 0), time(17, 0)),
]

SUNRISE_DENTAL = ProspectSeed(
    business_id=UUID("22222222-2222-2222-2222-222222222228"),
    owner_user_id=UUID("11111111-1111-1111-1111-111111111118"),
    name="Sunrise Dental of Bellevue",
    vertical="dental",
    business_phone="+14254509500",
    address="1200 112th Ave NE #C222, Bellevue, WA 98004",
    service_area_radius_miles=15,
    weekly_slots=_SUNRISE_WEEKLY_SLOTS,
    providers=[
        ProviderSeed(
            id=UUID("33333333-3333-3333-3333-333333333381"),
            name="Dr. Edward Im",
            skills=["general_dentistry", "restorative", "cosmetic", "implants", "emergency"],
        ),
        ProviderSeed(
            id=UUID("33333333-3333-3333-3333-333333333382"),
            name="Dr. Gina Gu",
            skills=["general_dentistry", "restorative", "orthodontic_consult", "emergency"],
        ),
    ],
    # Sunrise doesn't publish prices, so the catalog carries none.
    services=[
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444481"),
            name="New Patient Exam, X-rays & Cleaning",
            duration_min=90,
            price_min=None,
            price_max=None,
            intake_questions=["dental_insurance", "last_dental_visit", "current_concerns"],
            resources=["dentist"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444482"),
            name="Checkup & Cleaning",
            duration_min=60,
            price_min=None,
            price_max=None,
            intake_questions=["dental_insurance", "current_concerns"],
            resources=["dentist"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444483"),
            name="Emergency Visit (toothache, broken tooth)",
            duration_min=45,
            price_min=None,
            price_max=None,
            intake_questions=["symptoms", "pain_level", "swelling_or_bleeding", "dental_insurance"],
            resources=["dentist"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444484"),
            name="Crown, Filling or Root Canal Consultation",
            duration_min=45,
            price_min=None,
            price_max=None,
            intake_questions=["tooth_or_area", "symptoms", "dental_insurance"],
            resources=["dentist"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444485"),
            name="Dental Implant Consultation",
            duration_min=45,
            price_min=None,
            price_max=None,
            intake_questions=["missing_teeth", "prior_implants", "dental_insurance"],
            resources=["dentist"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444486"),
            name="Cosmetic Consultation (veneers, bonding, contouring)",
            duration_min=30,
            price_min=None,
            price_max=None,
            intake_questions=["cosmetic_goals", "timeline"],
            resources=["dentist"],
        ),
    ],
    fact_sheet_name="About Sunrise Dental of Bellevue — Dentists, Hours & Visits",
    fact_sheet=(
        "Sunrise Dental of Bellevue is a family, general, cosmetic, and restorative dental "
        'practice. Tagline: "Care You Can Trust."\n'
        "Address: 1200 112th Ave NE #C222, Bellevue, WA 98004. Phone: 425-450-9500. "
        "Text: 425-484-7316.\n"
        "Hours: Monday 9am-5pm; Tuesday-Thursday 8am-6pm; Friday 8am-5pm; Saturday 9am-5pm; "
        "closed Sunday.\n\n"
        "Dentists you can book through this line:\n"
        "- Dr. Edward Im, D.D.S. — General dentist. Grew up in Redmond; valedictorian of "
        "Seattle University; attended Creighton medical school and served as a US Army medical "
        "officer before graduating with distinction from the Medical College of Virginia School "
        "of Dentistry. Member of the ADA, WSDA, and Seattle-King County Dental Society.\n"
        "- Dr. Gina (Gaoman) Gu, D.D.S., M.S.D., PhD — General dentist with advanced orthodontic "
        "training in China, Japan, and the US and more than 38 years in dentistry. Earned her "
        "MSD at the University of Washington; with Sunrise Dental since 2007.\n"
        "Other dentists at the practice (Dr. Betsy Mosquera, periodontist; Dr. Julie Kim; "
        "Dr. Sophon Heng; Dr. Buu-Chau Do) can be requested — take a message and the team will "
        "follow up.\n\n"
        "Services: preventive care and cleanings, fillings, crowns, bridges, inlays/onlays, "
        "dentures, dental implants and mini implants, root canal therapy, extractions, gum "
        "disease treatment and scaling/root planing, soft tissue grafting, sinus lift, veneers, "
        "bonding, tooth contouring, sports mouth guards, bruxism (grinding) care, oral sedation, "
        "and emergency dental care. Technology: cone beam imaging, digital scanner, digital "
        "X-rays.\n"
        "Pricing: not published online. Costs depend on the exam and insurance; the office "
        "provides an estimate before treatment.\n"
        "Payment: cash, checks, and credit cards. Financing through CareCredit.\n"
        "New patient special: lifetime complimentary at-home teeth whitening after the initial "
        "exam, X-rays, and cleaning; refills at each 6-month checkup."
    ),
    website_pages=[
        "https://www.sunrisedentalbellevue.com/",
        "https://www.sunrisedentalbellevue.com/about",
        "https://www.sunrisedentalbellevue.com/about/meet-the-dentists",
        "https://www.sunrisedentalbellevue.com/about/meet-the-team",
        "https://www.sunrisedentalbellevue.com/contact",
        "https://www.sunrisedentalbellevue.com/services",
        "https://www.sunrisedentalbellevue.com/patient-resources/financial-options",
        "https://www.sunrisedentalbellevue.com/patient-resources/special-offers",
        "https://www.sunrisedentalbellevue.com/services/general-family-dentistry/preventive-dentistry",
        "https://www.sunrisedentalbellevue.com/services/restorative-dentistry/dental-crowns",
        "https://www.sunrisedentalbellevue.com/services/restorative-dentistry/dentures",
        "https://www.sunrisedentalbellevue.com/services/dental-implants/",
        "https://www.sunrisedentalbellevue.com/services/root-canal-therapy",
        "https://www.sunrisedentalbellevue.com/services/periodontics/gum-disease-treatment",
        "https://www.sunrisedentalbellevue.com/services/cosmetic-dentistry/dental-veneers",
        "https://www.sunrisedentalbellevue.com/services/general-family-dentistry/tooth-extractions",
        "https://www.sunrisedentalbellevue.com/services/sedation-dentistry/oral-sedation",
    ],
    # Their site builder left template tokens unfilled on the live site
    # ("Call [practice_name] in [city] at [phone]"). Phrase-level fixes first.
    token_fixes=[
        (r"Dr\.\s+\[doctor_name\]\s+and\s+associates", "Dr. Edward Im and associates"),
        (r"Ready\s+to\s+meet\s+\[dr_type5\]\?", "Ready to meet our dentists?"),
        (r"\[dr_last5\]\s+", ""),
        (r"\[practice_name\]", "Sunrise Dental of Bellevue"),
        (r"\[city\]", "Bellevue"),
        (r"\[state\]", "Washington"),
        (r"\[st\]", "WA"),
        (r"\[phone\]", "425-450-9500"),
    ],
)

_SAM_WEEKLY_SLOTS: list[WeeklySlot] = [
    *[(weekday, time(10, 0), time(18, 0)) for weekday in range(0, 6)],
    (6, time(10, 0), time(16, 0)),
]

# The site is http-only (no TLS), so every page URL must stay http://.
_SAM_SITE = "http://www.samincometax.com"

SAM_INCOME_TAX = ProspectSeed(
    business_id=UUID("22222222-2222-2222-2222-222222222229"),
    owner_user_id=UUID("11111111-1111-1111-1111-111111111119"),
    name="Sam Income Tax",
    vertical="tax_accounting",
    business_phone="+12063222226",
    address="4005 Factoria Square Mall SE, Bellevue, WA 98006",
    service_area_radius_miles=25,
    weekly_slots=_SAM_WEEKLY_SLOTS,
    providers=[
        ProviderSeed(
            id=UUID("33333333-3333-3333-3333-333333333391"),
            name="Man Sam",
            skills=["individual_tax", "business_tax", "tax_planning", "bookkeeping", "payroll"],
        ),
    ],
    services=[
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444491"),
            name="Free Consultation (new clients)",
            duration_min=30,
            price_min=Decimal("0.00"),
            price_max=Decimal("0.00"),
            intake_questions=["what_you_need_help_with", "individual_or_business"],
            resources=["tax_preparer"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444492"),
            name="Individual Tax Return Preparation",
            duration_min=60,
            price_min=None,
            price_max=None,
            intake_questions=[
                "filing_status",
                "income_types",
                "prior_year_return_available",
                "tax_years",
            ],
            resources=["tax_preparer"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444493"),
            name="Business Tax Return Preparation",
            duration_min=90,
            price_min=None,
            price_max=None,
            intake_questions=["business_entity_type", "tax_years", "bookkeeping_software"],
            resources=["tax_preparer"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444494"),
            name="Tax Planning Consultation",
            duration_min=60,
            price_min=None,
            price_max=None,
            intake_questions=["individual_or_business", "planning_goals"],
            resources=["tax_preparer"],
        ),
        ServiceSeed(
            id=UUID("44444444-4444-4444-4444-444444444495"),
            name="Bookkeeping & Payroll Consultation",
            duration_min=45,
            price_min=None,
            price_max=None,
            intake_questions=[
                "business_entity_type",
                "number_of_employees",
                "bookkeeping_software",
            ],
            resources=["tax_preparer"],
        ),
    ],
    fact_sheet_name="About Sam Income Tax — Services, Hours & How to Work With Us",
    fact_sheet=(
        "Sam Income Tax is a tax preparation and accounting firm in Bellevue, WA serving "
        "individuals, self-employed people, and small and medium-size businesses. "
        "Man Sam is the firm's tax professional and handles appointments. The firm is "
        "accepting new clients and offers a free consultation.\n"
        "Office: 4005 Factoria Square Mall SE, Bellevue, WA 98006 (inside Factoria Mall).\n"
        "Phone: (206) 322-2226 or (206) 778-3361. Email: pro@samincometax.com.\n"
        "Hours (year-round): Monday-Saturday 10am-6pm, Sunday 10am-4pm. Appointments "
        "preferred; extended-hour appointments available on request during tax season. "
        "Closed on all holidays.\n\n"
        "Ways to work with the firm: (1) mail in or drop off documents at the office, "
        "(2) email documents to pro@samincometax.com, (3) upload documents through the secure "
        "client portal (registration approval is faster if you let the office know), "
        "(4) virtual appointments over Zoom or Microsoft Teams (appointment only), or "
        "(5) visit the office (appointment preferred). A tax organizer can be started online "
        "before the appointment.\n\n"
        "Services for individuals: individual tax return preparation with e-file and direct "
        "deposit, extensions, estimated tax calculations for the self-employed, tax planning "
        "and tax-saving strategies, and help resolving mistakes or problems with the IRS.\n"
        "Services for businesses: federal and state business tax returns, sales tax and "
        "payroll tax compliance, entity selection (S-Corp, C-Corp, LLC), profit and loss "
        "statements, bookkeeping (accounts payable/receivable, bank reconciliations, general "
        "ledger, clean-up, 1099s/1096), payroll processing, and QuickBooks help.\n"
        "Pricing: not published online; fees depend on the complexity of the return or "
        "engagement and are discussed at the free consultation."
    ),
    website_pages=[
        f"{_SAM_SITE}/index.php",
        f"{_SAM_SITE}/firmprofile.php",
        f"{_SAM_SITE}/contact.php",
        f"{_SAM_SITE}/indservices.php",
        f"{_SAM_SITE}/taxprep1.php",
        f"{_SAM_SITE}/taxprep-business.php",
        f"{_SAM_SITE}/taxplanning.php",
        f"{_SAM_SITE}/taxstrategies-individuals.php",
        f"{_SAM_SITE}/taxstrategies-businessowners.php",
        f"{_SAM_SITE}/BookkeepingServices.php",
        f"{_SAM_SITE}/payrollservice.php",
        f"{_SAM_SITE}/smallbiz.php",
        f"{_SAM_SITE}/taxrefunds.php",
    ],
    # Every page repeats a sidebar contact form, "latest news" tabs and a login modal.
    extra_strip_selectors=("#sidebar", "#sticky", ".modal"),
    name_pages_by_heading=True,
)

PROSPECTS: list[ProspectSeed] = [PNW_GOLF, SUNRISE_DENTAL, SAM_INCOME_TAX]


# ── Seeding ──────────────────────────────────────────────────────────────────


async def seed_prospect_records(session: AsyncSession, prospect: ProspectSeed) -> None:
    """Upsert the business, owner membership, providers, services, agents and fact sheet.

    Business settings are converged on every run (plain ``upsert`` is
    get-or-create), but keys set later by other tools — the Vapi assistant id
    and phone number — are preserved.
    """
    business = await upsert(
        session,
        Business,
        prospect.business_id,
        dict(
            name=prospect.name,
            timezone="America/Los_Angeles",
            vertical=prospect.vertical,
            business_phone=prospect.business_phone,
            plan="pilot",
            settings_json=default_business_settings(),
        ),
    )
    business.name = prospect.name
    business.vertical = prospect.vertical
    business.business_phone = prospect.business_phone
    business.settings_json = {
        **default_business_settings(),
        **business.settings_json,
        "hours": business_hours_from_slots(prospect.weekly_slots),
        # Native Avansa calendar — no Google Calendar integration for demos.
        "booking_mode": "calendar",
        "address": prospect.address,
        "service_area_radius_miles": prospect.service_area_radius_miles,
    }

    # auth_provider_id stays unset: login resolves David's home business via his
    # already-linked admin row, and this membership only adds a switch target.
    await upsert_demo_user(
        session,
        pk=prospect.owner_user_id,
        business_id=prospect.business_id,
        email=DEMO_OWNER_EMAIL,
        auth_provider_id=None,
    )

    for provider in prospect.providers:
        provider_row = await upsert(
            session,
            Provider,
            provider.id,
            dict(
                business_id=prospect.business_id,
                name=provider.name,
                skills_json=provider.skills,
                home_base_address=prospect.address,
            ),
        )
        provider_row.name = provider.name
        provider_row.skills_json = provider.skills
        await ensure_provider_availability(session, provider.id, prospect.weekly_slots)

    for service in prospect.services:
        service_fields = dict(
            business_id=prospect.business_id,
            name=service.name,
            duration_min=service.duration_min,
            price_range_min=service.price_min,
            price_range_max=service.price_max,
            intake_schema_json={"questions": service.intake_questions},
            resources_required_json=service.resources,
        )
        service_row = await upsert(session, ServiceCatalogItem, service.id, service_fields)
        for column, value in service_fields.items():
            setattr(service_row, column, value)

    await ensure_default_agents(session, prospect.business_id)

    # The fact sheet is keyed by name; a changed fact sheet replaces the old one
    # so edits above reach the agent on the next run.
    await session.execute(
        delete(KnowledgeSource).where(
            KnowledgeSource.business_id == prospect.business_id,
            KnowledgeSource.source_type == "text",
            KnowledgeSource.name == prospect.fact_sheet_name,
            KnowledgeSource.content != prospect.fact_sheet,
        )
    )
    existing_fact_sheet = (
        await session.execute(
            select(KnowledgeSource.id).where(
                KnowledgeSource.business_id == prospect.business_id,
                KnowledgeSource.name == prospect.fact_sheet_name,
            )
        )
    ).first()
    if existing_fact_sheet is None:
        session.add(
            KnowledgeSource(
                business_id=prospect.business_id,
                source_type="text",
                name=prospect.fact_sheet_name,
                status="pending",
                content=prospect.fact_sheet,
            )
        )


async def seed_website_pages(
    session: AsyncSession,
    prospect: ProspectSeed,
    refresh: bool,
) -> int:
    """Add the prospect's website pages to its knowledge base as url sources.

    Pages are fetched and cleaned here (not at ingest time) so chrome stripping
    and template-token fixes apply; the cleaned text is stored as the source's
    content and ``ingest_source`` indexes it as-is.

    Args:
        session: Open session inside a transaction.
        prospect: The prospect whose pages to add.
        refresh: Delete this prospect's existing url sources first and re-fetch all.

    Returns:
        Number of pages added.
    """
    if refresh:
        await session.execute(
            delete(KnowledgeSource).where(
                KnowledgeSource.business_id == prospect.business_id,
                KnowledgeSource.source_type == "url",
            )
        )

    existing_urls = set(
        (
            await session.execute(
                select(KnowledgeSource.source_uri).where(
                    KnowledgeSource.business_id == prospect.business_id,
                    KnowledgeSource.source_type == "url",
                )
            )
        ).scalars()
    )

    added = 0
    for url in prospect.website_pages:
        if url in existing_urls:
            continue
        title, text = await fetch_website_page(prospect, url)
        session.add(
            KnowledgeSource(
                business_id=prospect.business_id,
                source_type="url",
                name=title[:255],
                source_uri=url,
                content=text,
                status="pending",
                crawl_mode="exact",
            )
        )
        added += 1
    return added


async def index_pending_sources(business_ids: list[UUID]) -> None:
    """Chunk and embed pending knowledge sources for the given businesses only.

    Scoped to the prospects so a prod run never touches another tenant's
    pending uploads. Each source gets its own session, like the API's
    background ingest task.
    """
    async with AsyncSessionLocal() as session:
        pending = (
            await session.execute(
                select(KnowledgeSource.id, KnowledgeSource.name).where(
                    KnowledgeSource.business_id.in_(business_ids),
                    KnowledgeSource.status == "pending",
                )
            )
        ).all()

    print(f"\nIndexing {len(pending)} knowledge source(s)…")
    for source_id, name in pending:
        async with AsyncSessionLocal() as session:
            await ingest_source(source_id, session)
        print(f"  ✓ {name}")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument(
        "--refresh-knowledge",
        action="store_true",
        help="Delete and re-fetch every prospect's website pages.",
    )
    return parser.parse_args()


async def main() -> None:
    args = _parse_args()

    for prospect in PROSPECTS:
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await seed_prospect_records(session, prospect)
                pages_added = await seed_website_pages(session, prospect, args.refresh_knowledge)
        print(f"✓ seeded {prospect.name}")
        print(f"   business_id (widget data-business-id): {prospect.business_id}")
        print(f"   website pages added: {pages_added}")

    await index_pending_sources([prospect.business_id for prospect in PROSPECTS])
    print("Done.")


if __name__ == "__main__":
    asyncio.run(main())
