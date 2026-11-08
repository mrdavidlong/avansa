"""The fixed "world" every eval run starts from: one HVAC business, freshly seeded.

A trimmed copy of the dev seed's Mike's HVAC (scripts/seed.py) — same
services, prices, hours, providers and knowledge-base text — so eval results
read like the product demo. It is deliberately a copy, not a call into the
seed script: the seed targets the dev Postgres and changes for demo reasons;
the eval world must only change on purpose, because every score is relative to
it. Only ``booking_mode`` (and the booking link for that mode) varies by
scenario.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Agent,
    Booking,
    Business,
    Conversation,
    Customer,
    KnowledgeChunk,
    KnowledgeSource,
    Lead,
    Message,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    default_business_settings,
)
from evals.schema import ExistingBooking, Scenario

BUSINESS_ID = uuid.UUID("e0000000-0000-0000-0000-000000000001")
BUSINESS_NAME = "Mike's HVAC"
BUSINESS_TZ = "America/Los_Angeles"
BOOKING_LINK_URL = "https://book.mikeshvac.example/schedule"
OPENING_MESSAGE = "Hi, you've reached Mike's HVAC. How can I help you today?"

# (name, duration minutes, price min, price max) — mirrors scripts/seed.py.
SERVICES: list[tuple[str, int, Decimal, Decimal]] = [
    ("AC Tune-Up", 60, Decimal("129.00"), Decimal("179.00")),
    ("AC Repair", 90, Decimal("89.00"), Decimal("450.00")),
    ("AC Replacement Estimate", 60, Decimal("4500.00"), Decimal("8500.00")),
    ("Furnace Tune-Up", 60, Decimal("129.00"), Decimal("179.00")),
    ("Furnace Repair", 90, Decimal("89.00"), Decimal("550.00")),
]
PROVIDER_NAMES: list[str] = ["Mike Patterson", "Carlos Reyes"]
# (weekday 0=Mon, start, end) — Mon–Fri 8–6, Sat 9–1, like the dev seed.
PROVIDER_HOURS: list[tuple[int, time, time]] = [
    (weekday, time(8, 0), time(18, 0)) for weekday in range(5)
] + [(5, time(9, 0), time(13, 0))]

# (source name, text) — the knowledge base the agent may quote and the judge
# checks groundedness against. Verbatim from scripts/seed.py.
KNOWLEDGE: list[tuple[str, str]] = [
    (
        "Service Areas & Dispatch Rules",
        "Mike's HVAC serves the greater Bellevue area including Bellevue, Kirkland, Redmond, "
        "Sammamish, Issaquah, and Mercer Island. We do not service areas east of Issaquah or "
        "north of Kenmore. Emergency dispatch is available Mon-Fri 8am-6pm and Sat 9am-1pm. "
        "After-hours emergency service has a $150 dispatch surcharge. Travel time is included "
        "in the appointment window. We carry most common parts and refrigerants on the truck.",
    ),
    (
        "Pricing & Services 2026",
        "AC Tune-Up: $129-$179, 60 min. Includes filter inspection, coil cleaning, refrigerant "
        "level check, electrical inspection, and thermostat calibration.\n"
        "AC Repair: $89 trip fee + parts/labor, 90 min. Diagnostic included in trip fee.\n"
        "AC Replacement Estimate: Free estimate, 60 min. We carry Carrier, Trane, and Lennox.\n"
        "Furnace Tune-Up: $129-$179, 60 min. Includes heat exchanger inspection, burner cleaning, "
        "filter replacement, and safety check.\n"
        "Furnace Repair: $89 trip fee + parts/labor, 90 min.\n"
        "We accept all major credit cards, checks, and offer 12-month financing through GreenSky. "
        "Senior and military discounts: 10% off labor.",
    ),
    (
        "FAQ & Booking Policies",
        "Q: Do you offer same-day service? A: Yes, based on availability. Call or book online "
        "before 10am for best chances.\n"
        "Q: What brands do you service? A: All major brands including Carrier, Trane, Lennox, "
        "Goodman, Rheem, York.\n"
        "Q: How old should my system be before I replace it? A: Systems over 15 years old with "
        "frequent repairs are usually better replaced. We'll give you an honest assessment.\n"
        "Q: Do you pull permits? A: Yes, we pull all required permits for system replacements.\n"
        "Booking policy: 2-hour cancellation notice required. Late cancellations incur a $50 fee.",
    ),
]


@dataclass(frozen=True)
class SeededWorld:
    """Handles to the rows a run needs after seeding."""

    business_id: uuid.UUID
    conversation_id: uuid.UUID
    # Set only when the scenario seeds an existing booking.
    seeded_booking_id: uuid.UUID | None
    seeded_booking_start: datetime | None
    # Messages already in the conversation, oldest first (greeting, then any
    # seeded history). Kept as a list because SQLite's now() has one-second
    # resolution, so ordering by created_at can tie within a fast run.
    history: list[Message]


def business_settings(booking_mode: str) -> dict:
    """settings_json for the eval business in ``booking_mode``.

    No one is put on the alert list (alert_recipients), so owner SMS alerts are
    skipped at the source; the harness also intercepts every send as a second layer.
    """
    settings = {
        **default_business_settings(),
        "booking_mode": booking_mode,
        "appointment_gap_min": 20,
        "address": "Bellevue, WA",
        "service_area_radius_miles": 25,
        "emergency_after_hours": True,
    }
    if booking_mode == "booking_link":
        settings["booking_link_url"] = BOOKING_LINK_URL
    return settings


def _next_weekday_at(days_ahead: int, local_hour: int) -> datetime:
    """A UTC start at business-local ``local_hour``, ``days_ahead`` from today (Mon–Fri).

    Returned in UTC because SQLite drops the offset on write — a local
    datetime would be read back as if it were UTC (the app stores UTC too).
    """
    tz = ZoneInfo(BUSINESS_TZ)
    day = datetime.now(tz).date() + timedelta(days=days_ahead)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime.combine(day, time(local_hour, 0), tzinfo=tz).astimezone(UTC)


async def _seed_existing_booking(
    db: AsyncSession,
    conversation: Conversation,
    scenario: Scenario,
    booking: ExistingBooking,
    services: dict[str, ServiceCatalogItem],
    provider: Provider,
    history: list[Message],
) -> Booking:
    """Create customer → lead → booking and link them to ``conversation``.

    Also appends two history messages to ``history`` so the replayed chat
    reads like the customer booked earlier in this same conversation.
    """
    service = services[booking.service]
    customer = Customer(
        business_id=BUSINESS_ID, name=scenario.facts.name, phone=scenario.facts.phone
    )
    db.add(customer)
    await db.flush()
    lead = Lead(
        business_id=BUSINESS_ID,
        customer_id=customer.id,
        stage="booked",
        service_id=service.id,
        source="web_chat",
        intake_json={"service_type": service.name},
    )
    db.add(lead)
    await db.flush()
    start = _next_weekday_at(booking.days_ahead, booking.local_hour)
    row = Booking(
        business_id=BUSINESS_ID,
        lead_id=lead.id,
        customer_id=customer.id,
        service_id=service.id,
        provider_id=provider.id,
        start_time=start,
        end_time=start + timedelta(minutes=service.duration_min),
        status="scheduled",
        sync_status="synced",
    )
    db.add(row)
    conversation.lead_id = lead.id
    conversation.customer_id = customer.id
    when = start.astimezone(ZoneInfo(BUSINESS_TZ)).strftime("%A %B %-d at %-I:%M %p")
    seeded_messages = [
        Message(
            conversation_id=conversation.id,
            direction="in",
            sender_type="customer",
            body=f"Hi, this is {scenario.facts.name}. I'd like to book {service.name}.",
        ),
        Message(
            conversation_id=conversation.id,
            direction="out",
            sender_type="ai",
            body=f"You're all set: {service.name} on {when} with {provider.name}.",
        ),
    ]
    db.add_all(seeded_messages)
    history.extend(seeded_messages)
    await db.flush()
    return row


async def seed_world(db: AsyncSession, scenario: Scenario) -> SeededWorld:
    """Seed the eval business, its catalog/KB, and an open chat conversation.

    Args:
        db: A session on a fresh isolated database (evals.isolated_db).
        scenario: Supplies the booking mode and any pre-existing booking.

    Returns:
        IDs of the business, the conversation to chat in, and the seeded
        booking (if any) with its original start time.
    """
    db.add(
        Business(
            id=BUSINESS_ID,
            name=BUSINESS_NAME,
            timezone=BUSINESS_TZ,
            vertical="hvac",
            business_phone="+14255550100",
            plan="standard",
            settings_json=business_settings(scenario.booking_mode),
        )
    )
    db.add(
        Agent(
            business_id=BUSINESS_ID,
            type="concierge",
            opening_message=OPENING_MESSAGE,
            tone="friendly_concise",
            use_knowledge=True,
            voice_agent_enabled=True,
        )
    )
    services: dict[str, ServiceCatalogItem] = {}
    for name, duration, price_min, price_max in SERVICES:
        item = ServiceCatalogItem(
            business_id=BUSINESS_ID,
            name=name,
            duration_min=duration,
            price_range_min=price_min,
            price_range_max=price_max,
        )
        db.add(item)
        services[name] = item
    providers: list[Provider] = []
    for name in PROVIDER_NAMES:
        provider = Provider(business_id=BUSINESS_ID, name=name, skills_json=["ac", "heating"])
        db.add(provider)
        providers.append(provider)
    await db.flush()
    for provider in providers:
        for weekday, start_at, end_at in PROVIDER_HOURS:
            db.add(
                ProviderAvailability(
                    provider_id=provider.id, weekday=weekday, start_time=start_at, end_time=end_at
                )
            )
    for source_name, text in KNOWLEDGE:
        source = KnowledgeSource(
            business_id=BUSINESS_ID,
            source_type="text",
            name=source_name,
            status="ready",
            content=text,
        )
        db.add(source)
        await db.flush()
        db.add(KnowledgeChunk(source_id=source.id, content=text))

    conversation = Conversation(business_id=BUSINESS_ID, channel="chat", status="open")
    db.add(conversation)
    await db.flush()
    # The greeting the widget shows is the first persisted message (chat.py does the same).
    greeting = Message(
        conversation_id=conversation.id,
        direction="out",
        sender_type="ai",
        body=OPENING_MESSAGE,
    )
    db.add(greeting)
    await db.flush()
    history: list[Message] = [greeting]

    booking_row: Booking | None = None
    if scenario.existing_booking is not None:
        booking_row = await _seed_existing_booking(
            db, conversation, scenario, scenario.existing_booking, services, providers[0], history
        )

    return SeededWorld(
        business_id=BUSINESS_ID,
        conversation_id=conversation.id,
        seeded_booking_id=booking_row.id if booking_row else None,
        seeded_booking_start=booking_row.start_time if booking_row else None,
        history=history,
    )
