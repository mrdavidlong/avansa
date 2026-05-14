"""Seed the database with one sample business: Mike's HVAC.

Idempotent — uses fixed UUIDs so re-running upserts rather than duplicating.
Run with::

    make seed

The owner user UUID and business UUID match the dev-fallback in
app/core/auth.py, so the API can serve this data without real Supabase auth.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.models import (
    Agent,
    Booking,
    Business,
    Customer,
    default_business_settings,
    KnowledgeSource,
    Lead,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    User,
)

# Stable UUIDs so seed is idempotent and dev-auth fallback knows the business_id.
BUSINESS_ID = UUID("22222222-2222-2222-2222-222222222222")
OWNER_ID = UUID("11111111-1111-1111-1111-111111111111")
# Second seeded business so the platform-admin switcher has something to
# switch to in dev. Minimal seed — name + vertical only.
SECOND_BUSINESS_ID = UUID("22222222-2222-2222-2222-222222222223")
# Avansa staff user — platform_admin=True, so /admin/businesses works and the
# sidebar renders the switcher when logged in as this user.
ADMIN_USER_ID = UUID("11111111-1111-1111-1111-111111111112")
PROVIDER_MIKE_ID = UUID("33333333-3333-3333-3333-333333333333")
PROVIDER_CARLOS_ID = UUID("33333333-3333-3333-3333-333333333334")
SERVICE_AC_TUNEUP_ID = UUID("44444444-4444-4444-4444-444444444401")
SERVICE_AC_REPAIR_ID = UUID("44444444-4444-4444-4444-444444444402")
SERVICE_AC_REPLACE_ID = UUID("44444444-4444-4444-4444-444444444403")
SERVICE_FURNACE_TUNEUP_ID = UUID("44444444-4444-4444-4444-444444444404")
SERVICE_FURNACE_REPAIR_ID = UUID("44444444-4444-4444-4444-444444444405")
CUSTOMER_A_ID = UUID("55555555-5555-5555-5555-555555555501")
CUSTOMER_B_ID = UUID("55555555-5555-5555-5555-555555555502")
LEAD_A_ID = UUID("66666666-6666-6666-6666-666666666601")
LEAD_B_ID = UUID("66666666-6666-6666-6666-666666666602")
BOOKING_ID = UUID("77777777-7777-7777-7777-777777777701")


async def upsert(session: AsyncSession, model, pk_value, defaults: dict):
    """Get-or-create by primary key. Returns the row."""
    obj = await session.get(model, pk_value)
    if obj is None:
        obj = model(id=pk_value, **defaults)
        session.add(obj)
        await session.flush()
    return obj


async def seed(session: AsyncSession) -> None:
    # ── Business ───────────────────────────────────────────────────────────
    await upsert(
        session,
        Business,
        BUSINESS_ID,
        dict(
            name="Mike's HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            business_phone="+14255550100",
            plan="standard",
            settings_json={
                **default_business_settings(),
                "address": "Bellevue, WA",
                "service_area_radius_miles": 25,
                "emergency_after_hours": True,
            },
        ),
    )

    # ── Owner user ─────────────────────────────────────────────────────────
    await upsert(
        session,
        User,
        OWNER_ID,
        dict(
            business_id=BUSINESS_ID,
            email="mike@mikeshvac.example.com",
            role="owner",
            auth_provider_id=None,  # filled when David hooks up Supabase
        ),
    )

    # ── Second business (so the admin switcher has somewhere to go) ────────
    await upsert(
        session,
        Business,
        SECOND_BUSINESS_ID,
        dict(
            name="Glow Med Spa",
            timezone="America/Los_Angeles",
            vertical="med_spa",
            business_phone="+14255550101",
            plan="pilot",
            settings_json={**default_business_settings(), "address": "Seattle, WA"},
        ),
    )

    # ── Platform admin (David / Avansa staff) ──────────────────────────────
    # Attached to Mike's HVAC so login resolves to a valid business; the
    # platform_admin flag lets him impersonate any tenant via the header.
    await upsert(
        session,
        User,
        ADMIN_USER_ID,
        dict(
            business_id=BUSINESS_ID,
            email="david@avansa.ai",
            role="owner",
            platform_admin=True,
            auth_provider_id=None,
        ),
    )

    # ── Providers (technicians) ────────────────────────────────────────────
    await upsert(
        session,
        Provider,
        PROVIDER_MIKE_ID,
        dict(
            business_id=BUSINESS_ID,
            name="Mike Patterson",
            skills_json=["ac", "heating", "diagnostic", "install"],
            home_base_address="Bellevue, WA",
        ),
    )
    await upsert(
        session,
        Provider,
        PROVIDER_CARLOS_ID,
        dict(
            business_id=BUSINESS_ID,
            name="Carlos Reyes",
            skills_json=["ac", "heating", "diagnostic"],
            home_base_address="Kirkland, WA",
        ),
    )

    # Availability — both Mon–Fri 8a–6p, Sat 9a–1p.
    for provider_id in (PROVIDER_MIKE_ID, PROVIDER_CARLOS_ID):
        for weekday in range(0, 5):  # Mon–Fri
            session.add(
                ProviderAvailability(
                    provider_id=provider_id,
                    weekday=weekday,
                    start_time=time(8, 0),
                    end_time=time(18, 0),
                )
            )
        session.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=5,  # Sat
                start_time=time(9, 0),
                end_time=time(13, 0),
            )
        )

    # ── Service catalog ────────────────────────────────────────────────────
    services = [
        (
            SERVICE_AC_TUNEUP_ID,
            "AC Tune-Up",
            60,
            Decimal("129.00"),
            Decimal("179.00"),
            {"questions": ["system_age_years", "last_service_year"]},
        ),
        (
            SERVICE_AC_REPAIR_ID,
            "AC Repair",
            90,
            Decimal("89.00"),  # trip fee, repair extra
            Decimal("450.00"),
            {"questions": ["symptom", "system_age_years", "thermostat_reading"]},
        ),
        (
            SERVICE_AC_REPLACE_ID,
            "AC Replacement Estimate",
            60,
            Decimal("4500.00"),
            Decimal("8500.00"),
            {"questions": ["home_sqft", "current_system_age", "ductwork_condition"]},
        ),
        (
            SERVICE_FURNACE_TUNEUP_ID,
            "Furnace Tune-Up",
            60,
            Decimal("129.00"),
            Decimal("179.00"),
            {"questions": ["system_age_years", "last_service_year"]},
        ),
        (
            SERVICE_FURNACE_REPAIR_ID,
            "Furnace Repair",
            90,
            Decimal("89.00"),
            Decimal("550.00"),
            {"questions": ["symptom", "system_age_years", "error_codes"]},
        ),
    ]
    for sid, name, duration, pmin, pmax, schema in services:
        await upsert(
            session,
            ServiceCatalogItem,
            sid,
            dict(
                business_id=BUSINESS_ID,
                name=name,
                duration_min=duration,
                price_range_min=pmin,
                price_range_max=pmax,
                intake_schema_json=schema,
                resources_required_json=["technician"],
            ),
        )

    # ── Customers ──────────────────────────────────────────────────────────
    await upsert(
        session,
        Customer,
        CUSTOMER_A_ID,
        dict(
            business_id=BUSINESS_ID,
            name="Jennifer Park",
            phone="+12065551234",
            email="jpark@example.com",
            address="1234 Main St, Bellevue, WA 98004",
            preferences_json={"contact_method": "sms"},
        ),
    )
    await upsert(
        session,
        Customer,
        CUSTOMER_B_ID,
        dict(
            business_id=BUSINESS_ID,
            name="Robert Kim",
            phone="+12065552468",
            email="rkim@example.com",
            address="5678 Oak Ave, Kirkland, WA 98033",
        ),
    )

    # ── Leads ──────────────────────────────────────────────────────────────
    await upsert(
        session,
        Lead,
        LEAD_A_ID,
        dict(
            business_id=BUSINESS_ID,
            customer_id=CUSTOMER_A_ID,
            stage="qualified",
            service_id=SERVICE_AC_TUNEUP_ID,
            source="vapi_inbound",
            intake_json={"system_age_years": 6, "last_service_year": 2023},
            score=70,
        ),
    )
    await upsert(
        session,
        Lead,
        LEAD_B_ID,
        dict(
            business_id=BUSINESS_ID,
            customer_id=CUSTOMER_B_ID,
            stage="booked",
            service_id=SERVICE_AC_REPAIR_ID,
            source="vapi_inbound",
            intake_json={
                "symptom": "not cooling",
                "system_age_years": 12,
                "thermostat_reading": "78F set, 82F room",
            },
            score=90,
        ),
    )

    # ── Bookings ───────────────────────────────────────────────────────────
    # Fixed datetime (2026-05-15 10am PT = 17:00 UTC) so re-runs upsert, not duplicate.
    booking_start = datetime(2026, 5, 15, 17, 0, 0, tzinfo=timezone.utc)
    await upsert(
        session,
        Booking,
        BOOKING_ID,
        dict(
            business_id=BUSINESS_ID,
            lead_id=LEAD_B_ID,
            customer_id=CUSTOMER_B_ID,
            service_id=SERVICE_AC_REPAIR_ID,
            provider_id=PROVIDER_MIKE_ID,
            start_time=booking_start,
            end_time=booking_start + timedelta(minutes=90),
            status="scheduled",
            external_system="google_calendar",
            sync_status="pending",
        ),
    )

    # ── Knowledge sources ──────────────────────────────────────────────────
    session.add(
        KnowledgeSource(
            business_id=BUSINESS_ID,
            source_type="text",
            name="Service area & dispatch rules",
            status="pending",
            source_uri=None,
        )
    )
    session.add(
        KnowledgeSource(
            business_id=BUSINESS_ID,
            source_type="text",
            name="Pricing sheet — 2026",
            status="pending",
            source_uri=None,
        )
    )

    # ── Agents (default config for a new business) ─────────────────────────
    for agent_type in ("concierge", "qualification", "booking", "followup"):
        session.add(
            Agent(
                business_id=BUSINESS_ID,
                type=agent_type,
                instructions=None,  # falls back to defaults in code
                opening_message=None,
                use_knowledge=True,
                tone="friendly_concise",
                voice_agent_enabled=True,
            )
        )

    print("✓ seeded Mike's HVAC")
    print(f"   business_id:        {BUSINESS_ID}")
    print(f"   owner_id:           {OWNER_ID}")
    print(f"   second_business_id: {SECOND_BUSINESS_ID} (Glow Med Spa)")
    print(f"   admin_user_id:      {ADMIN_USER_ID} (david@avansa.ai)")


async def main() -> None:
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await seed(session)


if __name__ == "__main__":
    asyncio.run(main())
