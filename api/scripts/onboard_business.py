"""Onboard a business from a spec file: settings, services, providers, knowledge base.

Each business is described by one TOML spec in ``scripts/businesses/`` (see
``clubhouse_golf.toml`` for a booking-link business and ``pnw_golf.toml`` for a
calendar business with providers). The spec holds everything an owner would
otherwise type into Settings: hours, booking mode (and booking link), service
catalog with durations and prices, bookable providers, a curated fact sheet,
and the exact website pages to index into the knowledge base.

Safe to run against prod: it only touches the businesses named in the specs it
is given, and only indexes knowledge sources that belong to them. Idempotent —
re-running converges business/provider/service rows and skips website pages
that are already indexed. ``--refresh-knowledge`` deletes and re-fetches the
website pages (e.g. when the business updated its site).

The spec models below are deliberately the shape a future onboarding API would
accept (docs/BACKLOG.md → "Onboarding API + one-page onboarding form").

Usage::

    cd api
    # 1. Find the business's own pages (other domains are dropped):
    uv run python scripts/onboard_business.py --discover https://example.com/
    # 2. Write scripts/businesses/<slug>.toml, then:
    uv run python scripts/onboard_business.py --spec scripts/businesses/<slug>.toml
    uv run python scripts/onboard_business.py --all                 # every spec
    set -a; . ./.env.prod; set +a; uv run python scripts/onboard_business.py --spec ...  # prod

Then give the business a voice line::

    uv run python scripts/provision_phones.py --business-id <id> --area-code 425

Full walkthrough: docs/OPERATIONS.md → "Onboarding a business".
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import tomllib
import uuid
from datetime import time
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

# Run as `python scripts/onboard_business.py` or import as
# `scripts.onboard_business` (tests) — either way the sibling seed.py helpers
# must be importable.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from seed import (  # noqa: E402
    ensure_default_agents,
    ensure_provider_availability,
    upsert,
    upsert_demo_user,
)

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    BOOKING_MODES,
    Business,
    KnowledgeSource,
    Provider,
    ServiceCatalogItem,
    default_business_settings,
    normalize_skill_tag,
)
from app.services.knowledge_ingestion import (  # noqa: E402
    _fetch_raw_html,
    _parse_html,
    discover_pages,
    ingest_source,
)

# Where the checked-in business specs live; `--all` onboards every *.toml here.
SPECS_DIR = Path(__file__).resolve().parent / "businesses"

# The Avansa staff login that owns onboarded demo businesses unless a spec
# names a different owner.
DEFAULT_OWNER_EMAIL = "david@avansa.ai"

# Booking mode for a spec that leaves `booking_mode` out: the native Avansa
# calendar, so a demo books real slots without a Google Calendar connection.
DEFAULT_BOOKING_MODE = "calendar"

WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

# Page chrome stripped before converting a page to text. Menus, headers and
# footers repeat on every page, so indexing them buries the real content in
# duplicate chunks (Sam Income Tax pages are ~28KB of menu around ~2KB of copy).
COMMON_STRIP_SELECTORS = ("nav", "header", "footer", "script", "style", "noscript", "form")

# A markdown heading line in parsed page text, e.g. "## Tax Planning".
HEADING_PATTERN = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.MULTILINE)

# A template token a site builder forgot to fill in, e.g. "[practice_name]".
UNFILLED_TOKEN_PATTERN = re.compile(r"\[[a-z][a-z0-9_]*\]")

# An "HH:MM" 24-hour clock time, as stored in settings_json.hours.
CLOCK_TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"

# Pause before retrying a failed knowledge source. Back-to-back attempts hit the
# same dropped pooler connection; a few seconds lets the pooler recover.
INDEX_RETRY_DELAY_SECONDS = 5

# Upper bound on pages `--discover` fetches; small-business sites are far below it.
DISCOVER_PAGE_LIMIT = 50

# A weekly availability window: (weekday 0=Mon..6=Sun, opens, closes).
WeeklySlot = tuple[int, time, time]


# ── Spec models ──────────────────────────────────────────────────────────────


class _SpecModel(BaseModel):
    """Base for spec sections: unknown keys are errors, so a typo never silently drops a field."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class OpeningHours(_SpecModel):
    """One day's opening window, in the business's local time."""

    open: str = Field(pattern=CLOCK_TIME_PATTERN)  # "HH:MM", e.g. "08:00"
    close: str = Field(pattern=CLOCK_TIME_PATTERN)  # "HH:MM", must be after `open`

    @model_validator(mode="after")
    def _closes_after_opening(self) -> OpeningHours:
        if self.close <= self.open:
            raise ValueError(f"close {self.close} must be after open {self.open}")
        return self


class ProviderSpec(_SpecModel):
    """One bookable person (only used for slot booking in calendar mode)."""

    # Optional fixed id; omitted ids are derived from (business_id, name).
    id: UUID | None = None
    name: str = Field(min_length=1)
    skills: list[str] = []  # service tags this provider performs, e.g. "club_fitting"


class ServiceSpec(_SpecModel):
    """One entry in the service catalog the agent quotes from."""

    # Optional fixed id; omitted ids are derived from (business_id, name).
    id: UUID | None = None
    name: str = Field(min_length=1)
    duration_min: int = Field(gt=0)  # appointment length in minutes
    # Dollars. Leave both unset when the business doesn't publish a price; the
    # agent then falls back to the knowledge base (the indexed website pages).
    # price_min alone renders as "from $X".
    price_min: Decimal | None = Field(default=None, ge=0)
    price_max: Decimal | None = Field(default=None, ge=0)
    # What the price covers when it isn't the whole cost, e.g. "diagnostic visit
    # only; parts and labor quoted on site". The agent says it with the price.
    # One line, up to 200 characters (see re-run note below).
    price_note: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[^\n]+$")
    intake_questions: list[str] = []  # intake field keys the agent should collect
    resources: list[str] = []  # resource roles required, e.g. "dentist"
    # Provider skills needed to be booked for it, e.g. ["dry_eye"]; matched
    # against providers' `skills`. Empty = any provider (see re-run note below).
    required_skills: list[str] = []

    @model_validator(mode="after")
    def _price_range_is_ordered(self) -> ServiceSpec:
        if self.price_max is not None and self.price_min is None:
            raise ValueError(f"{self.name}: price_max needs a price_min")
        if self.price_min is not None and self.price_max is not None:
            if self.price_max < self.price_min:
                raise ValueError(f"{self.name}: price_max is below price_min")
        return self


class FactSheetSpec(_SpecModel):
    """Curated facts indexed as a text knowledge source, for things the agent must get right."""

    name: str = Field(min_length=1, max_length=255)  # knowledge-source title; also its identity
    text: str = Field(min_length=1)


class WebsiteSpec(_SpecModel):
    """Which of the business's own web pages to index, and how to clean them."""

    pages: list[str] = []  # exact page URLs; other domains must be left out by hand
    # Site-specific CSS selectors to strip in addition to COMMON_STRIP_SELECTORS.
    extra_strip_selectors: list[str] = []
    # Ordered (regex pattern, replacement) fixes for unfilled template tokens.
    token_fixes: list[tuple[str, str]] = []
    # Name pages by their first heading instead of <title>, for sites that use
    # one <title> on every page (the knowledge list would be indistinguishable).
    name_pages_by_heading: bool = False


class BusinessSpec(_SpecModel):
    """Everything needed to stand up one business, as read from its TOML spec."""

    business_id: UUID
    # Optional fixed id of the owner's membership row; derived from
    # (business_id, owner_email) when omitted.
    owner_user_id: UUID | None = None
    owner_email: str = DEFAULT_OWNER_EMAIL  # login that gets an owner membership
    name: str = Field(min_length=1)
    vertical: str = Field(min_length=1)  # free-form tag, e.g. "golf_entertainment"
    timezone: str = "America/Los_Angeles"  # IANA zone the hours are in
    business_phone: str = Field(pattern=r"^\+\d{10,15}$")  # real public number, E.164
    address: str = Field(min_length=1)
    service_area_radius_miles: int = Field(default=15, gt=0)
    description: str = ""  # optional "About this business" paragraph for the prompt
    # One of app.models.BOOKING_MODES; see CLAUDE.md "booking mode". Onboarded
    # demos default to the native calendar (needs providers), unlike a business
    # created in the app, which starts in "none".
    booking_mode: str = DEFAULT_BOOKING_MODE
    booking_link_url: str | None = None  # required in booking_link mode, unused otherwise
    hours: dict[str, OpeningHours]  # weekday name ("monday") → opening window; omit = closed
    providers: list[ProviderSpec] = []
    services: list[ServiceSpec] = Field(min_length=1)
    fact_sheet: FactSheetSpec
    website: WebsiteSpec = WebsiteSpec()

    @model_validator(mode="after")
    def _consistent(self) -> BusinessSpec:
        unknown_days = set(self.hours) - set(WEEKDAY_NAMES)
        if unknown_days:
            raise ValueError(f"unknown weekday(s) in hours: {sorted(unknown_days)}")
        if not self.hours:
            raise ValueError("hours must list at least one open day")
        if self.booking_mode not in BOOKING_MODES:
            raise ValueError(f"booking_mode must be one of {sorted(BOOKING_MODES)}")
        if self.booking_mode == "booking_link" and not (self.booking_link_url or "").startswith(
            "https://"
        ):
            raise ValueError("booking_link mode needs an https:// booking_link_url")
        if self.booking_mode != "booking_link" and self.booking_link_url:
            raise ValueError("booking_link_url is only used in booking_link mode")
        if self.booking_mode == "calendar" and not self.providers:
            raise ValueError("calendar mode needs at least one provider to book")
        for kind, names in (
            ("service", [service.name for service in self.services]),
            ("provider", [provider.name for provider in self.providers]),
        ):
            duplicates = sorted({name for name in names if names.count(name) > 1})
            if duplicates:
                raise ValueError(f"duplicate {kind} name(s): {duplicates}")
        return self

    # Derived ids use uuid5 under the business id, so they are stable across
    # runs and environments without hand-picking a UUID per row.

    @property
    def resolved_owner_user_id(self) -> UUID:
        return self.owner_user_id or uuid.uuid5(self.business_id, f"owner:{self.owner_email}")

    def provider_id(self, provider: ProviderSpec) -> UUID:
        return provider.id or uuid.uuid5(self.business_id, f"provider:{provider.name}")

    def service_id(self, service: ServiceSpec) -> UUID:
        return service.id or uuid.uuid5(self.business_id, f"service:{service.name}")

    @property
    def weekly_slots(self) -> list[WeeklySlot]:
        """Opening hours as (weekday, opens, closes) windows, Monday first."""
        return [
            (
                WEEKDAY_NAMES.index(day),
                time.fromisoformat(self.hours[day].open),
                time.fromisoformat(self.hours[day].close),
            )
            for day in WEEKDAY_NAMES
            if day in self.hours
        ]


def load_spec(path: Path) -> BusinessSpec:
    """Read and validate one TOML business spec.

    Raises:
        pydantic.ValidationError: the spec is missing a field or inconsistent
            (e.g. booking_link mode without a link).
        tomllib.TOMLDecodeError: the file isn't valid TOML.
    """
    with path.open("rb") as spec_file:
        return BusinessSpec.model_validate(tomllib.load(spec_file))


def all_spec_paths() -> list[Path]:
    """Every checked-in business spec, sorted by file name."""
    return sorted(SPECS_DIR.glob("*.toml"))


# ── Website pages ────────────────────────────────────────────────────────────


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


def page_html_to_text(html: str, extra_strip_selectors: list[str]) -> tuple[str, str]:
    """Strip repeated page chrome, then convert to text with the ingestion parser.

    Returns:
        (page title, text). The title comes from the unstripped page so it
        survives even though ``<head>`` scripts are removed.
    """
    title, _ = _parse_html(html)
    soup = BeautifulSoup(html, "html.parser")
    for selector in (*COMMON_STRIP_SELECTORS, *extra_strip_selectors):
        for element in soup.select(selector):
            element.decompose()
    _, text = _parse_html(str(soup))
    return title, text


async def fetch_website_page(spec: BusinessSpec, url: str) -> tuple[str, str]:
    """Fetch one website page and return its (title, cleaned text).

    Raises:
        httpx.HTTPStatusError: the page didn't load (e.g. a renamed URL).
        ValueError: the page produced no text or kept unfilled template tokens.
    """
    html = await _fetch_raw_html(url)
    title, text = page_html_to_text(html, spec.website.extra_strip_selectors)
    if not text.strip():
        raise ValueError(f"No text extracted from {url}")
    text = clean_page_text(text, spec.website.token_fixes, url)
    if spec.website.name_pages_by_heading:
        heading = HEADING_PATTERN.search(text)
        if heading:
            title = f"{spec.name} — {heading.group(1).strip('*_ ')}"
    return title or url, text


# ── Seeding ──────────────────────────────────────────────────────────────────


async def seed_business_records(session: AsyncSession, spec: BusinessSpec) -> list[str]:
    """Upsert the business, owner membership, providers, services, agents and fact sheet.

    Business settings are converged on every run (plain ``upsert`` is
    get-or-create), but keys set later by other tools — the Vapi assistant id
    and phone number — are preserved.

    Returns:
        Names of services in the DB for this business that the spec doesn't
        list (e.g. renamed in the spec, or added by the owner in the
        dashboard). They are reported, never deleted: bookings may point at them.
    """
    business = await upsert(
        session,
        Business,
        spec.business_id,
        dict(
            name=spec.name,
            timezone=spec.timezone,
            vertical=spec.vertical,
            business_phone=spec.business_phone,
            plan="pilot",
            settings_json=default_business_settings(),
        ),
    )
    business.name = spec.name
    business.timezone = spec.timezone
    business.vertical = spec.vertical
    business.business_phone = spec.business_phone
    settings = {
        **default_business_settings(),
        **business.settings_json,
        "hours": {day: window.model_dump() for day, window in spec.hours.items()},
        "booking_mode": spec.booking_mode,
        "address": spec.address,
        "service_area_radius_miles": spec.service_area_radius_miles,
    }
    # Optional keys are set but never removed: an owner may have saved a booking
    # link in Settings, and it is ignored outside booking_link mode anyway.
    for setting_key, setting_value in (
        ("booking_link_url", spec.booking_link_url),
        ("description", spec.description),
    ):
        if setting_value:
            settings[setting_key] = setting_value
    business.settings_json = settings

    # auth_provider_id stays unset: login resolves the owner's home business
    # via their already-linked row, and this membership only adds a switch target.
    await upsert_demo_user(
        session,
        pk=spec.resolved_owner_user_id,
        business_id=spec.business_id,
        email=spec.owner_email,
        auth_provider_id=None,
    )

    for provider in spec.providers:
        provider_id = spec.provider_id(provider)
        provider_row = await upsert(
            session,
            Provider,
            provider_id,
            dict(
                business_id=spec.business_id,
                name=provider.name,
                skills_json=provider.skills,
                home_base_address=spec.address,
            ),
        )
        provider_row.name = provider.name
        provider_row.skills_json = provider.skills
        await ensure_provider_availability(session, provider_id, spec.weekly_slots)

    for service in spec.services:
        service_fields = dict(
            business_id=spec.business_id,
            name=service.name,
            duration_min=service.duration_min,
            price_range_min=service.price_min,
            price_range_max=service.price_max,
            intake_schema_json={"questions": service.intake_questions},
            resources_required_json=service.resources,
        )
        # Only a spec that lists required skills sets them. Owners also pick
        # them in Settings → Services, and a re-run of a spec that never
        # mentioned skills must not wipe those choices.
        if service.required_skills:
            service_fields["required_skills_json"] = [
                normalize_skill_tag(skill) for skill in service.required_skills
            ]
        # The same goes for the price note, also editable there.
        if service.price_note:
            service_fields["price_note"] = service.price_note
        service_row = await upsert(
            session, ServiceCatalogItem, spec.service_id(service), service_fields
        )
        for column, value in service_fields.items():
            setattr(service_row, column, value)

    await ensure_default_agents(session, spec.business_id)

    # The fact sheet is keyed by name; a changed fact sheet replaces the old one
    # so edits to the spec reach the agent on the next run.
    await session.execute(
        delete(KnowledgeSource).where(
            KnowledgeSource.business_id == spec.business_id,
            KnowledgeSource.source_type == "text",
            KnowledgeSource.name == spec.fact_sheet.name,
            KnowledgeSource.content != spec.fact_sheet.text,
        )
    )
    existing_fact_sheet = (
        await session.execute(
            select(KnowledgeSource.id).where(
                KnowledgeSource.business_id == spec.business_id,
                KnowledgeSource.name == spec.fact_sheet.name,
            )
        )
    ).first()
    if existing_fact_sheet is None:
        session.add(
            KnowledgeSource(
                business_id=spec.business_id,
                source_type="text",
                name=spec.fact_sheet.name,
                status="pending",
                content=spec.fact_sheet.text,
            )
        )

    await session.flush()
    spec_service_ids = {spec.service_id(service) for service in spec.services}
    return sorted(
        name
        for service_id, name in (
            await session.execute(
                select(ServiceCatalogItem.id, ServiceCatalogItem.name).where(
                    ServiceCatalogItem.business_id == spec.business_id
                )
            )
        ).all()
        if service_id not in spec_service_ids
    )


async def seed_website_pages(session: AsyncSession, spec: BusinessSpec, refresh: bool) -> int:
    """Add the business's website pages to its knowledge base as url sources.

    Pages are fetched and cleaned here (not at ingest time) so chrome stripping
    and template-token fixes apply; the cleaned text is stored as the source's
    content and ``ingest_source`` indexes it as-is.

    Args:
        session: Open session inside a transaction.
        spec: The business whose pages to add.
        refresh: Delete this business's existing url sources first and re-fetch all.

    Returns:
        Number of pages added.
    """
    if refresh:
        await session.execute(
            delete(KnowledgeSource).where(
                KnowledgeSource.business_id == spec.business_id,
                KnowledgeSource.source_type == "url",
            )
        )

    existing_urls = set(
        (
            await session.execute(
                select(KnowledgeSource.source_uri).where(
                    KnowledgeSource.business_id == spec.business_id,
                    KnowledgeSource.source_type == "url",
                )
            )
        ).scalars()
    )

    added = 0
    for url in spec.website.pages:
        if url in existing_urls:
            continue
        title, text = await fetch_website_page(spec, url)
        session.add(
            KnowledgeSource(
                business_id=spec.business_id,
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


async def index_pending_sources(business_ids: list[UUID]) -> list[str]:
    """Chunk and embed pending knowledge sources for the given businesses only.

    Scoped to these businesses so a prod run never touches another tenant's
    pending uploads. Each source gets its own session and one retry: long runs
    against the prod pooler intermittently drop connections, and a fresh
    session usually succeeds (docs/BACKLOG.md, prospect-demo findings).

    Returns:
        Names of sources that failed twice. They are left in "failed" status.
    """
    async with AsyncSessionLocal() as session:
        pending = (
            await session.execute(
                select(KnowledgeSource.id, KnowledgeSource.name).where(
                    KnowledgeSource.business_id.in_(business_ids),
                    KnowledgeSource.status.in_(("pending", "failed")),
                )
            )
        ).all()

    print(f"\nIndexing {len(pending)} knowledge source(s)…")
    failed: list[str] = []
    for source_id, name in pending:
        for attempt in (1, 2):
            try:
                async with AsyncSessionLocal() as session:
                    await ingest_source(source_id, session)
                print(f"  ✓ {name}")
                break
            except Exception as error:  # retried once, then reported below
                print(f"  ✗ {name} (attempt {attempt}): {error!r}")
                if attempt == 1:
                    await asyncio.sleep(INDEX_RETRY_DELAY_SECONDS)
        else:
            failed.append(name)
    return failed


async def onboard(spec_paths: list[Path], refresh_knowledge: bool) -> int:
    """Onboard every spec, then index their knowledge.

    Returns:
        Process exit code: 0 on success, 1 if any knowledge source failed to index.
    """
    specs = [load_spec(path) for path in spec_paths]  # validate all before writing any
    for spec in specs:
        async with AsyncSessionLocal() as session:
            async with session.begin():
                extra_services = await seed_business_records(session, spec)
                pages_added = await seed_website_pages(session, spec, refresh_knowledge)
        print(f"✓ onboarded {spec.name}")
        print(f"   business_id (widget data-business-id): {spec.business_id}")
        print(f"   booking_mode: {spec.booking_mode}")
        print(f"   services: {len(spec.services)}, providers: {len(spec.providers)}")
        print(f"   website pages added: {pages_added}")
        if extra_services:
            print(f"   ⚠ services in the DB but not in the spec (left alone): {extra_services}")

    failed = await index_pending_sources([spec.business_id for spec in specs])
    if failed:
        print(f"\n✗ {len(failed)} source(s) failed to index; re-run to retry: {failed}")
        return 1
    print("Done.")
    return 0


async def print_discovered_pages(url: str) -> None:
    """Print the site's same-domain pages as a ready-to-paste ``[website]`` block.

    Uses the knowledge crawler's domain mode (sitemap first, then link BFS),
    which already drops links to other domains (social, booking vendors, etc.).
    Review the list: careers or legal pages may not be worth indexing.
    """
    pages = await discover_pages(url, "domain", DISCOVER_PAGE_LIMIT)
    if not pages:
        raise SystemExit(f"No pages discovered at {url}")
    print(f"# {len(pages)} page(s) on {url} — paste into the spec, drop any you don't want.")
    print(f'# Suggested new business_id = "{uuid.uuid4()}"')
    print("[website]")
    print("pages = [")
    for page in pages:
        print(f'    "{page["url"]}",  # {page["title"]}')
    print("]")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--spec",
        type=Path,
        action="append",
        help="Business spec TOML to onboard. Repeat for several.",
    )
    target.add_argument("--all", action="store_true", help=f"Onboard every spec in {SPECS_DIR}.")
    target.add_argument(
        "--discover",
        metavar="URL",
        help="Print the site's same-domain pages for a new spec; touches no database.",
    )
    parser.add_argument(
        "--refresh-knowledge",
        action="store_true",
        help="Delete and re-fetch the website pages of the onboarded businesses.",
    )
    return parser.parse_args()


async def main() -> int:
    args = _parse_args()
    if args.discover:
        await print_discovered_pages(args.discover)
        return 0
    return await onboard(args.spec or all_spec_paths(), args.refresh_knowledge)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
