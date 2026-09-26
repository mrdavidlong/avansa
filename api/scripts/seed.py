"""Seed the database with one sample business: Mike's HVAC.

Idempotent — uses fixed UUIDs so re-running upserts rather than duplicating.
Run with::

    make seed

The owner user UUID and business UUID match the dev-fallback in
app/core/auth.py, so the API can serve this data without real Supabase auth.

To link the seeded owner to a Supabase user (so the demo can sign in via the
login page), set ``DEMO_OWNER_AUTH_PROVIDER_ID`` to the Supabase user's UUID
before running ``make seed``. Same for the admin: ``ADMIN_AUTH_PROVIDER_ID``.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Push api/.env values into os.environ so the os.getenv() calls below see
# DEMO_OWNER_EMAIL / DEMO_OWNER_AUTH_PROVIDER_ID / DEMO_OWNER2_* / ADMIN_*.
# pydantic-settings loads .env into the Settings instance but never back into
# os.environ, so without this the seed silently falls back to hardcoded
# defaults regardless of what's in .env.
load_dotenv()

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models import (
    Agent,
    Booking,
    Business,
    Customer,
    default_business_settings,
    Followup,
    KnowledgeSource,
    Lead,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    User,
)
from app.services.knowledge_ingestion import ingest_source

# Stable UUIDs so seed is idempotent and dev-auth fallback knows the business_id.
BUSINESS_ID = UUID("22222222-2222-2222-2222-222222222222")
OWNER_ID = UUID("11111111-1111-1111-1111-111111111111")
# Additional seeded businesses so the platform-admin switcher has realistic
# tenants to switch between in dev.
GLOW_MED_SPA_BUSINESS_ID = UUID("22222222-2222-2222-2222-222222222223")
SMITH_PARTNERS_BUSINESS_ID = UUID("22222222-2222-2222-2222-222222222225")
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
CUSTOMER_C_ID = UUID("55555555-5555-5555-5555-555555555503")
CUSTOMER_D_ID = UUID("55555555-5555-5555-5555-555555555504")
CUSTOMER_E_ID = UUID("55555555-5555-5555-5555-555555555505")
LEAD_A_ID = UUID("66666666-6666-6666-6666-666666666601")
LEAD_B_ID = UUID("66666666-6666-6666-6666-666666666602")
LEAD_C_ID = UUID("66666666-6666-6666-6666-666666666603")
LEAD_D_ID = UUID("66666666-6666-6666-6666-666666666604")
LEAD_E_ID = UUID("66666666-6666-6666-6666-666666666605")
BOOKING_ID = UUID("77777777-7777-7777-7777-777777777701")
BOOKING_TODAY_A_ID = UUID("77777777-7777-7777-7777-777777777702")
BOOKING_TODAY_B_ID = UUID("77777777-7777-7777-7777-777777777703")
BOOKING_SYNC_ERR_ID = UUID("77777777-7777-7777-7777-777777777704")
FOLLOWUP_MISSED_CALL_ID = UUID("88888888-8888-8888-8888-888888888801")
FOLLOWUP_QUOTE_ID = UUID("88888888-8888-8888-8888-888888888802")
FOLLOWUP_APPT_REMINDER_ID = UUID("88888888-8888-8888-8888-888888888803")

# Glow Med Spa
GLOW_PROVIDER_AVA_ID = UUID("33333333-3333-3333-3333-333333333341")
GLOW_PROVIDER_MAYA_ID = UUID("33333333-3333-3333-3333-333333333342")
GLOW_SERVICE_INJECTABLES_ID = UUID("44444444-4444-4444-4444-444444444431")
GLOW_SERVICE_LASER_ID = UUID("44444444-4444-4444-4444-444444444432")
GLOW_SERVICE_FACIAL_ID = UUID("44444444-4444-4444-4444-444444444433")
GLOW_SERVICE_MASSAGE_ID = UUID("44444444-4444-4444-4444-444444444434")

# Smith & Partners Law
SMITH_PROVIDER_ELENA_ID = UUID("33333333-3333-3333-3333-333333333351")
SMITH_PROVIDER_MARCUS_ID = UUID("33333333-3333-3333-3333-333333333352")
SMITH_SERVICE_PI_CONSULT_ID = UUID("44444444-4444-4444-4444-444444444441")
SMITH_SERVICE_FAMILY_CONSULT_ID = UUID("44444444-4444-4444-4444-444444444442")
SMITH_SERVICE_BUSINESS_CONSULT_ID = UUID("44444444-4444-4444-4444-444444444443")
SMITH_SERVICE_CONTRACT_REVIEW_ID = UUID("44444444-4444-4444-4444-444444444444")

# Vision Plus Optometry (Renton, WA) — business ID must match optometry_demo.html widget
VISION_PLUS_ID           = UUID("22222222-2222-2222-2222-222222222224")
VP_OWNER_ID              = UUID("11111111-1111-1111-1111-111111111114")
VP_PROVIDER_WONG_ID      = UUID("33333333-3333-3333-3333-333333333336")
VP_PROVIDER_AMY_ID       = UUID("33333333-3333-3333-3333-333333333337")
VP_SERVICE_EXAM_ID       = UUID("44444444-4444-4444-4444-444444444421")
VP_SERVICE_DRY_EYE_ID    = UUID("44444444-4444-4444-4444-444444444422")
VP_SERVICE_CL_FIT_ID     = UUID("44444444-4444-4444-4444-444444444423")
VP_SERVICE_PEDIATRIC_ID  = UUID("44444444-4444-4444-4444-444444444424")
VP_CUSTOMER_1_ID         = UUID("55555555-5555-5555-5555-555555555561")
VP_CUSTOMER_2_ID         = UUID("55555555-5555-5555-5555-555555555562")
VP_CUSTOMER_3_ID         = UUID("55555555-5555-5555-5555-555555555563")
VP_CUSTOMER_4_ID         = UUID("55555555-5555-5555-5555-555555555564")
VP_LEAD_1_ID             = UUID("66666666-6666-6666-6666-666666666671")
VP_LEAD_2_ID             = UUID("66666666-6666-6666-6666-666666666672")
VP_LEAD_3_ID             = UUID("66666666-6666-6666-6666-666666666673")
VP_LEAD_4_ID             = UUID("66666666-6666-6666-6666-666666666674")
VP_BOOKING_1_ID          = UUID("77777777-7777-7777-7777-777777777781")
VP_BOOKING_2_ID          = UUID("77777777-7777-7777-7777-777777777782")
VP_FOLLOWUP_REMINDER_ID  = UUID("88888888-8888-8888-8888-888888888821")
VP_FOLLOWUP_MISSED_ID    = UUID("88888888-8888-8888-8888-888888888822")

# NuMe Aesthetics (Seattle, WA) — med spa; business ID must match numeaesthetics_demo.html widget
NUME_BUSINESS_ID            = UUID("22222222-2222-2222-2222-222222222226")
NUME_OWNER_ID               = UUID("11111111-1111-1111-1111-111111111116")
NUME_PROVIDER_FUNG_ID       = UUID("33333333-3333-3333-3333-333333333361")
NUME_PROVIDER_GLORIA_ID     = UUID("33333333-3333-3333-3333-333333333362")
NUME_PROVIDER_BAILEY_ID     = UUID("33333333-3333-3333-3333-333333333363")
NUME_SVC_WRINKLE_ID         = UUID("44444444-4444-4444-4444-444444444461")
NUME_SVC_FILLER_ID          = UUID("44444444-4444-4444-4444-444444444462")
NUME_SVC_PRF_ID             = UUID("44444444-4444-4444-4444-444444444463")
NUME_SVC_FAT_CHIN_ID        = UUID("44444444-4444-4444-4444-444444444464")
NUME_SVC_XERF_ID            = UUID("44444444-4444-4444-4444-444444444465")
NUME_SVC_ULTHERAPY_ID       = UUID("44444444-4444-4444-4444-444444444466")
NUME_SVC_LUTRONIC_ULTRA_ID  = UUID("44444444-4444-4444-4444-444444444467")
NUME_SVC_LUTRONIC_GENIUS_ID = UUID("44444444-4444-4444-4444-444444444468")
NUME_SVC_LUTRONIC_CLARITY_ID= UUID("44444444-4444-4444-4444-444444444469")
NUME_SVC_SKIN_REJUV_ID      = UUID("44444444-4444-4444-4444-44444444446a")
NUME_SVC_SCAR_REVISION_ID   = UUID("44444444-4444-4444-4444-44444444446b")
NUME_SVC_MEDICAL_SKIN_ID    = UUID("44444444-4444-4444-4444-44444444446c")
NUME_SVC_EMSCULPT_ID        = UUID("44444444-4444-4444-4444-44444444446d")
NUME_SVC_LASER_HAIR_ID      = UUID("44444444-4444-4444-4444-44444444446e")
NUME_SVC_HAIR_RESTORE_ID    = UUID("44444444-4444-4444-4444-44444444446f")
NUME_SVC_IV_THERAPY_ID      = UUID("44444444-4444-4444-4444-444444444470")


async def upsert(session: AsyncSession, model, pk_value, defaults: dict):
    """Get-or-create by primary key. Returns the row."""
    obj = await session.get(model, pk_value)
    if obj is None:
        obj = model(id=pk_value, **defaults)
        session.add(obj)
        await session.flush()
    return obj


async def upsert_demo_user(
    session: AsyncSession,
    *,
    pk: UUID,
    business_id: UUID,
    email: str,
    auth_provider_id: str | None,
    role: str = "owner",
    platform_admin: bool = False,
) -> User:
    """Upsert a seeded demo user *and* converge their fields on re-run.

    Plain ``upsert`` is get-or-create — it never updates an existing row, so
    changing ``DEMO_OWNER_EMAIL`` / ``DEMO_OWNER_AUTH_PROVIDER_ID`` in
    ``api/.env`` would be silently ignored after the first seed run. The demo
    identities are special: they need to track current env values so the
    "click the link to a Supabase auth user" workflow actually converges.
    """
    user = await upsert(
        session,
        User,
        pk,
        dict(
            business_id=business_id,
            email=email,
            role=role,
            platform_admin=platform_admin,
            auth_provider_id=auth_provider_id,
        ),
    )
    user.email = email
    user.role = role
    user.platform_admin = platform_admin
    user.auth_provider_id = auth_provider_id
    return user


async def try_upsert(session: AsyncSession, model, pk_value, defaults: dict):
    """Upsert inside a savepoint; silently skips on any constraint violation."""
    try:
        async with session.begin_nested():
            await upsert(session, model, pk_value, defaults)
    except Exception:
        pass


async def ensure_default_agents(session: AsyncSession, business_id: UUID) -> None:
    for agent_type in ("concierge", "qualification", "booking", "followup"):
        existing_agent = (
            await session.execute(
                select(Agent).where(Agent.business_id == business_id, Agent.type == agent_type)
            )
        ).scalar_one_or_none()
        if existing_agent is None:
            session.add(
                Agent(
                    business_id=business_id,
                    type=agent_type,
                    instructions=None,
                    opening_message=None,
                    use_knowledge=True,
                    tone="friendly_concise",
                    voice_agent_enabled=True,
                )
            )


async def ensure_provider_availability(
    session: AsyncSession,
    provider_id: UUID,
    slots: list[tuple[int, time, time]],
) -> None:
    """Set this provider's availability to exactly `slots`, replacing any
    existing rows.

    Replace-all semantics keep seed runs idempotent across config changes —
    add-if-missing would leave stale rows behind when the configured hours
    change (e.g. tightening Sat 6a–6p to 9a–1p would silently keep both).
    """
    from sqlalchemy import delete

    await session.execute(
        delete(ProviderAvailability).where(ProviderAvailability.provider_id == provider_id)
    )
    for weekday, start_at, end_at in slots:
        session.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=weekday,
                start_time=start_at,
                end_time=end_at,
            )
        )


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
            # The demo business's public number is its own Avansa line, so when
            # the agent is asked "what's your number?" it gives a number that
            # actually answers. A 555 placeholder here reads as a real number to
            # the agent (the prompt's Contact section is authoritative), so it
            # would confidently tell callers to dial a dead line.
            business_phone="+14258328394",
            plan="standard",
            settings_json={
                **default_business_settings(),
                # Demo business explicitly opts into the full booking flow so
                # local dev, regression tests, and the marketing demo continue
                # to exercise get_availability / create_booking end to end.
                # Real new businesses default to "none" (no booking).
                "booking_mode": "calendar",
                # HVAC techs drive between jobs — opt into a 20-min gap between
                # appointments so back-to-back slots aren't offered. New
                # businesses default to 0 (in-office verticals book back-to-back).
                "appointment_gap_min": 20,
                "address": "Bellevue, WA",
                "service_area_radius_miles": 25,
                "emergency_after_hours": True,
                # vapi_phone_number is set by scripts/provision_phones.py after
                # a real Vapi number is provisioned; the value is E.164 and
                # paired with vapi_phone_number_id. We intentionally don't seed
                # a placeholder display string here because anywhere else in
                # the codebase that field means "an active Vapi line" — a
                # decorative value would mislead the script's idempotency
                # check and the dashboard's "Your AI phone number" UI.
            },
        ),
    )

    # ── Owner user ─────────────────────────────────────────────────────────
    # auth_provider_id links this row to a Supabase user (UUID from the
    # Supabase auth.users table). Set DEMO_OWNER_AUTH_PROVIDER_ID in .env to
    # pre-link the seed; otherwise the link is back-filled on first login by
    # api/app/core/auth.py.
    await upsert_demo_user(
        session,
        pk=OWNER_ID,
        business_id=BUSINESS_ID,
        email=os.getenv("DEMO_OWNER_EMAIL", "avansa.biz1@gmail.com"),
        auth_provider_id=os.getenv("DEMO_OWNER_AUTH_PROVIDER_ID"),
    )

    # ── Glow Med Spa ──────────────────────────────────────────────────────
    glow_business = await upsert(
        session,
        Business,
        GLOW_MED_SPA_BUSINESS_ID,
        dict(
            name="Glow Med Spa",
            timezone="America/Los_Angeles",
            vertical="med_spa",
            business_phone="+14255550110",
            plan="pilot",
            settings_json={
                **default_business_settings(),
                "address": "Bellevue, WA",
                "service_area_radius_miles": 15,
            },
        ),
    )
    glow_business.name = "Glow Med Spa"
    glow_business.timezone = "America/Los_Angeles"
    glow_business.vertical = "med_spa"
    glow_business.business_phone = "+14255550110"
    glow_business.plan = "pilot"
    glow_business.settings_json = {
        **default_business_settings(),
        **glow_business.settings_json,
        "address": "Bellevue, WA",
        "service_area_radius_miles": 15,
    }

    # ── Smith & Partners Law ──────────────────────────────────────────────
    law_business = await upsert(
        session,
        Business,
        SMITH_PARTNERS_BUSINESS_ID,
        dict(
            name="Smith & Partners",
            timezone="America/Los_Angeles",
            vertical="law_firm",
            business_phone=None,
            plan="pilot",
            settings_json={
                **default_business_settings(),
                "address": "Bellevue, WA",
                "service_area_radius_miles": 30,
            },
        ),
    )
    law_business.name = "Smith & Partners"
    law_business.timezone = "America/Los_Angeles"
    law_business.vertical = "law_firm"
    law_business.business_phone = None
    law_business.plan = "pilot"
    law_business.settings_json = {
        **default_business_settings(),
        **law_business.settings_json,
        "address": "Bellevue, WA",
        "service_area_radius_miles": 30,
    }

    # ── Platform admin (David / Avansa staff) ──────────────────────────────
    # Attached to Mike's HVAC so login resolves to a valid business; the
    # platform_admin flag lets him impersonate any tenant via the header.
    await upsert_demo_user(
        session,
        pk=ADMIN_USER_ID,
        business_id=BUSINESS_ID,
        email=os.getenv("ADMIN_EMAIL", "david@avansa.ai"),
        auth_provider_id=os.getenv("ADMIN_AUTH_PROVIDER_ID"),
        platform_admin=True,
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
    hvac_slots = [(weekday, time(8, 0), time(18, 0)) for weekday in range(0, 5)] + [
        (5, time(9, 0), time(13, 0))
    ]
    for provider_id in (PROVIDER_MIKE_ID, PROVIDER_CARLOS_ID):
        await ensure_provider_availability(session, provider_id, hvac_slots)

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
    await upsert(
        session,
        Customer,
        CUSTOMER_C_ID,
        dict(
            business_id=BUSINESS_ID,
            name="Sarah Chen",
            phone="+12065553001",
            email="schen@example.com",
            address="900 Bellevue Way NE, Bellevue, WA 98004",
            preferences_json={"contact_method": "sms"},
        ),
    )
    await upsert(
        session,
        Customer,
        CUSTOMER_D_ID,
        dict(
            business_id=BUSINESS_ID,
            name="Mike Rodriguez",
            phone="+12065554002",
            email="mrodriguez@example.com",
            address="1420 5th Ave, Seattle, WA 98101",
        ),
    )
    await upsert(
        session,
        Customer,
        CUSTOMER_E_ID,
        dict(
            business_id=BUSINESS_ID,
            name="Tom Hayes",
            phone="+12065555003",
            email="thayes@example.com",
            address="222 Mercer St, Seattle, WA 98109",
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
    # Missed-call recovery leads — these power the "Recovered leads" KPI
    await upsert(
        session,
        Lead,
        LEAD_C_ID,
        dict(
            business_id=BUSINESS_ID,
            customer_id=CUSTOMER_C_ID,
            stage="booked",
            service_id=SERVICE_AC_TUNEUP_ID,
            source="missed_call",
            intake_json={"system_age_years": 4, "last_service_year": 2024},
            score=80,
        ),
    )
    await upsert(
        session,
        Lead,
        LEAD_D_ID,
        dict(
            business_id=BUSINESS_ID,
            customer_id=CUSTOMER_D_ID,
            stage="qualified",
            service_id=SERVICE_FURNACE_REPAIR_ID,
            source="missed_call",
            intake_json={"symptom": "won't start", "system_age_years": 8},
            score=65,
        ),
    )
    await upsert(
        session,
        Lead,
        LEAD_E_ID,
        dict(
            business_id=BUSINESS_ID,
            customer_id=CUSTOMER_E_ID,
            stage="new",
            service_id=SERVICE_FURNACE_TUNEUP_ID,
            source="missed_call",
            intake_json={"system_age_years": 3},
            score=55,
        ),
    )

    # ── Bookings ───────────────────────────────────────────────────────────
    # Existing booking: 2026-05-15 10am PT = 17:00 UTC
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
            sync_status="synced",
        ),
    )
    # Today's bookings (2026-05-14 in PDT = UTC-7)
    # 10am PDT = 17:00 UTC; 2pm PDT = 21:00 UTC
    today_10am_utc = datetime(2026, 5, 14, 17, 0, 0, tzinfo=timezone.utc)
    today_2pm_utc = datetime(2026, 5, 14, 21, 0, 0, tzinfo=timezone.utc)
    # Use try_upsert so a re-run on a live DB skips on overlap constraint
    await try_upsert(
        session,
        Booking,
        BOOKING_TODAY_A_ID,
        dict(
            business_id=BUSINESS_ID,
            lead_id=LEAD_C_ID,
            customer_id=CUSTOMER_C_ID,
            service_id=SERVICE_AC_TUNEUP_ID,
            provider_id=PROVIDER_CARLOS_ID,  # Carlos handles 10am slot
            start_time=today_10am_utc,
            end_time=today_10am_utc + timedelta(minutes=60),
            status="scheduled",
            external_system="google_calendar",
            sync_status="synced",
        ),
    )
    await try_upsert(
        session,
        Booking,
        BOOKING_TODAY_B_ID,
        dict(
            business_id=BUSINESS_ID,
            lead_id=LEAD_E_ID,
            customer_id=CUSTOMER_E_ID,
            service_id=SERVICE_FURNACE_TUNEUP_ID,
            provider_id=PROVIDER_CARLOS_ID,
            start_time=today_2pm_utc,
            end_time=today_2pm_utc + timedelta(minutes=60),
            status="scheduled",
            external_system="google_calendar",
            sync_status="synced",
        ),
    )
    # Booking with sync error — populates the "Needs attention" alert
    sync_err_start = datetime(2026, 5, 14, 22, 0, 0, tzinfo=timezone.utc)  # 3pm PDT
    await try_upsert(
        session,
        Booking,
        BOOKING_SYNC_ERR_ID,
        dict(
            business_id=BUSINESS_ID,
            lead_id=LEAD_D_ID,
            customer_id=CUSTOMER_D_ID,
            service_id=SERVICE_FURNACE_REPAIR_ID,
            provider_id=PROVIDER_MIKE_ID,
            start_time=sync_err_start,
            end_time=sync_err_start + timedelta(minutes=90),
            status="scheduled",
            external_system="google_calendar",
            sync_status="error",
        ),
    )

    # ── Follow-ups ─────────────────────────────────────────────────────────
    # Overdue: due yesterday, still pending (fires "Needs attention")
    yesterday_10am = datetime(2026, 5, 13, 17, 0, 0, tzinfo=timezone.utc)  # 10am PDT
    await upsert(
        session,
        Followup,
        FOLLOWUP_MISSED_CALL_ID,
        dict(
            business_id=BUSINESS_ID,
            lead_id=LEAD_D_ID,
            trigger_type="missed_call_recovery",
            channel="sms",
            due_at=yesterday_10am,
            status="pending",
            payload_json={"message": "Hi! We missed your call — still need help with your furnace?"},
        ),
    )
    await upsert(
        session,
        Followup,
        FOLLOWUP_QUOTE_ID,
        dict(
            business_id=BUSINESS_ID,
            lead_id=LEAD_A_ID,
            trigger_type="quote_followup",
            channel="sms",
            due_at=today_2pm_utc,
            status="pending",
            payload_json={"message": "Following up on your AC tune-up quote — any questions?"},
        ),
    )
    await upsert(
        session,
        Followup,
        FOLLOWUP_APPT_REMINDER_ID,
        dict(
            business_id=BUSINESS_ID,
            trigger_type="appointment_reminder",
            channel="sms",
            due_at=today_10am_utc - timedelta(hours=1),  # 1h before appointment
            status="pending",
            payload_json={"message": "Reminder: Mike's HVAC arrives today at 10am for your AC tune-up."},
        ),
    )

    # ── Knowledge sources ──────────────────────────────────────────────────
    # Text content goes in the `content` column; source_uri is for URLs/file paths.
    # Ingestion is triggered after insert — requires OPENAI_API_KEY to embed.
    _hvac_knowledge = [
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
            "Q: Do you offer same-day service? A: Yes, based on availability. Call or book online before 10am for best chances.\n"
            "Q: What brands do you service? A: All major brands including Carrier, Trane, Lennox, Goodman, Rheem, York.\n"
            "Q: How old should my system be before I replace it? A: Systems over 15 years old with frequent repairs are usually "
            "better replaced. We'll give you an honest assessment.\n"
            "Q: Do you pull permits? A: Yes, we pull all required permits for system replacements.\n"
            "Booking policy: 2-hour cancellation notice required. Late cancellations incur a $50 fee.",
        ),
    ]
    for ks_name, ks_content in _hvac_knowledge:
        existing_ks = (
            await session.execute(
                select(KnowledgeSource).where(
                    KnowledgeSource.business_id == BUSINESS_ID,
                    KnowledgeSource.name == ks_name,
                ).limit(1)
            )
        ).scalars().first()
        if existing_ks is None:
            session.add(
                KnowledgeSource(
                    business_id=BUSINESS_ID,
                    source_type="text",
                    name=ks_name,
                    status="pending",
                    source_uri=None,
                    content=ks_content,
                )
            )

    # ── Agents (default config for a new business) ─────────────────────────
    await ensure_default_agents(session, BUSINESS_ID)

    # ── Glow Med Spa sample operations ────────────────────────────────────
    await upsert(
        session,
        Provider,
        GLOW_PROVIDER_AVA_ID,
        dict(
            business_id=GLOW_MED_SPA_BUSINESS_ID,
            name="Ava Monroe, RN",
            skills_json=["injectables", "laser", "skin_consult"],
            home_base_address="Bellevue, WA",
        ),
    )
    await upsert(
        session,
        Provider,
        GLOW_PROVIDER_MAYA_ID,
        dict(
            business_id=GLOW_MED_SPA_BUSINESS_ID,
            name="Maya Chen, LME",
            skills_json=["facials", "massage", "laser", "skin_consult"],
            home_base_address="Bellevue, WA",
        ),
    )
    glow_slots = [(weekday, time(9, 0), time(18, 0)) for weekday in range(0, 5)]
    glow_slots.append((5, time(10, 0), time(15, 0)))
    for glow_provider_id in (GLOW_PROVIDER_AVA_ID, GLOW_PROVIDER_MAYA_ID):
        await ensure_provider_availability(session, glow_provider_id, glow_slots)

    glow_services = [
        (
            GLOW_SERVICE_INJECTABLES_ID,
            "Injectables Consultation",
            45,
            Decimal("250.00"),
            Decimal("650.00"),
            {"questions": ["treatment_area", "prior_injectables", "pregnant_or_nursing", "desired_timeline"]},
            ["registered_nurse"],
        ),
        (
            GLOW_SERVICE_LASER_ID,
            "Laser Skin Treatment",
            60,
            Decimal("225.00"),
            Decimal("750.00"),
            {"questions": ["treatment_goal", "skin_type", "recent_sun_exposure", "prior_laser_treatments"]},
            ["licensed_esthetician", "laser_room"],
        ),
        (
            GLOW_SERVICE_FACIAL_ID,
            "Signature Facial",
            60,
            Decimal("140.00"),
            Decimal("220.00"),
            {"questions": ["skin_concerns", "sensitivity", "current_products", "event_date"]},
            ["licensed_esthetician"],
        ),
        (
            GLOW_SERVICE_MASSAGE_ID,
            "Therapeutic Massage",
            60,
            Decimal("120.00"),
            Decimal("180.00"),
            {"questions": ["focus_areas", "pressure_preference", "injuries_or_limitations"]},
            ["massage_therapist"],
        ),
    ]
    for sid, name, duration, pmin, pmax, schema, resources in glow_services:
        await upsert(
            session,
            ServiceCatalogItem,
            sid,
            dict(
                business_id=GLOW_MED_SPA_BUSINESS_ID,
                name=name,
                duration_min=duration,
                price_range_min=pmin,
                price_range_max=pmax,
                intake_schema_json=schema,
                resources_required_json=resources,
            ),
        )
    _glow_knowledge = [
        (
            "Treatment Menu & Pricing 2026",
            "Injectables Consultation: $250-$650, 45 min. Botox and filler consultations with Ava Monroe, RN. "
            "Contraindications: pregnancy, nursing, blood thinners, active infection at treatment site.\n"
            "Laser Skin Treatment: $225-$750, 60 min. Targets pigmentation, texture, and vascular lesions. "
            "Avoid if: recent sun exposure, active acne, isotretinoin use in past 6 months.\n"
            "Signature Facial: $140-$220, 60 min. Customized to skin type. Great for first-time clients.\n"
            "Therapeutic Massage: $120-$180, 60 min. Swedish, deep tissue, or prenatal available.",
        ),
        (
            "Policies & What to Expect",
            "New clients: arrive 10 min early to complete intake paperwork. Bring a list of current medications. "
            "Cancellation policy: 24-hour notice required; late cancellations charged 50% of service fee. "
            "Packages: purchase 3+ sessions for 15% discount. Packages expire 12 months from purchase date. "
            "Payment: Visa, Mastercard, Amex, HSA/FSA cards accepted. Financing via CareCredit available. "
            "Parking: free street parking and paid garage one block north on 108th Ave NE.",
        ),
    ]
    for ks_name, ks_content in _glow_knowledge:
        existing_ks = (
            await session.execute(
                select(KnowledgeSource).where(
                    KnowledgeSource.business_id == GLOW_MED_SPA_BUSINESS_ID,
                    KnowledgeSource.name == ks_name,
                ).limit(1)
            )
        ).scalars().first()
        if existing_ks is None:
            session.add(
                KnowledgeSource(
                    business_id=GLOW_MED_SPA_BUSINESS_ID,
                    source_type="text",
                    name=ks_name,
                    status="pending",
                    source_uri=None,
                    content=ks_content,
                )
            )
    await ensure_default_agents(session, GLOW_MED_SPA_BUSINESS_ID)

    # ── Smith & Partners Law sample operations ────────────────────────────
    await upsert(
        session,
        Provider,
        SMITH_PROVIDER_ELENA_ID,
        dict(
            business_id=SMITH_PARTNERS_BUSINESS_ID,
            name="Elena Smith",
            skills_json=["personal_injury", "family_law", "civil_litigation"],
            home_base_address="Bellevue, WA",
        ),
    )
    await upsert(
        session,
        Provider,
        SMITH_PROVIDER_MARCUS_ID,
        dict(
            business_id=SMITH_PARTNERS_BUSINESS_ID,
            name="Marcus Patel",
            skills_json=["business_law", "contract_review", "entity_formation"],
            home_base_address="Bellevue, WA",
        ),
    )
    law_slots = [(weekday, time(9, 0), time(17, 0)) for weekday in range(0, 5)]
    for law_provider_id in (SMITH_PROVIDER_ELENA_ID, SMITH_PROVIDER_MARCUS_ID):
        await ensure_provider_availability(session, law_provider_id, law_slots)

    law_services = [
        (
            SMITH_SERVICE_PI_CONSULT_ID,
            "Personal Injury Consultation",
            45,
            Decimal("0.00"),
            Decimal("0.00"),
            {"questions": ["incident_date", "injury_type", "insurance_claim_status", "police_report_available"]},
            ["attorney"],
        ),
        (
            SMITH_SERVICE_FAMILY_CONSULT_ID,
            "Family Law Consultation",
            60,
            Decimal("250.00"),
            Decimal("350.00"),
            {"questions": ["matter_type", "court_date", "children_involved", "existing_orders"]},
            ["attorney"],
        ),
        (
            SMITH_SERVICE_BUSINESS_CONSULT_ID,
            "Business Law Consultation",
            60,
            Decimal("300.00"),
            Decimal("450.00"),
            {"questions": ["business_stage", "legal_need", "entity_type", "deadline"]},
            ["attorney"],
        ),
        (
            SMITH_SERVICE_CONTRACT_REVIEW_ID,
            "Contract Review",
            45,
            Decimal("350.00"),
            Decimal("900.00"),
            {"questions": ["contract_type", "page_count", "review_deadline", "counterparty"]},
            ["attorney"],
        ),
    ]
    for sid, name, duration, pmin, pmax, schema, resources in law_services:
        await upsert(
            session,
            ServiceCatalogItem,
            sid,
            dict(
                business_id=SMITH_PARTNERS_BUSINESS_ID,
                name=name,
                duration_min=duration,
                price_range_min=pmin,
                price_range_max=pmax,
                intake_schema_json=schema,
                resources_required_json=resources,
            ),
        )
    _smith_knowledge = [
        (
            "Practice Areas & Consultation Types",
            "Personal Injury: Free initial consultation. Contingency fee (no recovery, no fee). "
            "Handles auto accidents, slip-and-fall, workplace injuries, wrongful death. "
            "We work with your medical providers to document injuries and negotiate with insurers.\n"
            "Family Law: $250-$350/hr. Divorce, custody, child support, domestic violence protection orders, "
            "prenuptial agreements. Elena Smith has 18 years of family law experience.\n"
            "Business Law: $300-$450/hr. Entity formation (LLC, S-Corp, Partnership), contract drafting, "
            "employment agreements, IP protection basics. Marcus Patel specializes in tech startups.\n"
            "Contract Review: $350-$900 flat fee depending on length and complexity.",
        ),
        (
            "Intake FAQ & Office Policies",
            "Q: What should I bring to my consultation? A: Any relevant documents — police reports, "
            "medical records, contracts, correspondence. Bring a photo ID.\n"
            "Q: Is my consultation confidential? A: Yes, attorney-client privilege applies from first contact.\n"
            "Q: Do you offer payment plans? A: Yes for hourly matters. Personal injury is contingency — no upfront cost.\n"
            "Q: How quickly can I get an appointment? A: Typically 2-5 business days; urgent matters same day.\n"
            "Office hours: Mon-Fri 9am-5pm. Evening and weekend consultations by appointment.\n"
            "Location: 1200 Fifth Ave, Suite 1400, Seattle, WA 98101 (parking validation provided).",
        ),
    ]
    for ks_name, ks_content in _smith_knowledge:
        existing_ks = (
            await session.execute(
                select(KnowledgeSource).where(
                    KnowledgeSource.business_id == SMITH_PARTNERS_BUSINESS_ID,
                    KnowledgeSource.name == ks_name,
                ).limit(1)
            )
        ).scalars().first()
        if existing_ks is None:
            session.add(
                KnowledgeSource(
                    business_id=SMITH_PARTNERS_BUSINESS_ID,
                    source_type="text",
                    name=ks_name,
                    status="pending",
                    source_uri=None,
                    content=ks_content,
                )
            )
    await ensure_default_agents(session, SMITH_PARTNERS_BUSINESS_ID)

    # ── Vision Plus Optometry ──────────────────────────────────────────────
    await upsert(
        session,
        Business,
        VISION_PLUS_ID,
        dict(
            name="Vision Plus",
            timezone="America/Los_Angeles",
            vertical="optometry",
            business_phone="+14252796580",
            plan="pilot",
            settings_json={
                **default_business_settings(),
                "address": "321 Burnett Ave S Suite 100, Renton, WA 98057",
                "service_area_radius_miles": 10,
                # vapi_phone_number intentionally unset — see Mike's HVAC for the rationale.
            },
        ),
    )

    # Owner — login as avansa.biz2@gmail.com to land in this tenant.
    # Linked to a real Supabase auth user via DEMO_OWNER2_AUTH_PROVIDER_ID.
    await upsert_demo_user(
        session,
        pk=VP_OWNER_ID,
        business_id=VISION_PLUS_ID,
        email=os.getenv("DEMO_OWNER2_EMAIL", "avansa.biz2@gmail.com"),
        auth_provider_id=os.getenv("DEMO_OWNER2_AUTH_PROVIDER_ID"),
    )

    # Providers (Dr. Wong and Dr. Amy)
    await upsert(
        session,
        Provider,
        VP_PROVIDER_WONG_ID,
        dict(
            business_id=VISION_PLUS_ID,
            name="Dr. Wong",
            skills_json=["comprehensive_exam", "dry_eye", "specialty_contacts", "glaucoma"],
            home_base_address="Renton, WA 98057",
        ),
    )
    await upsert(
        session,
        Provider,
        VP_PROVIDER_AMY_ID,
        dict(
            business_id=VISION_PLUS_ID,
            name="Dr. Amy",
            skills_json=["comprehensive_exam", "pediatric_eye_care", "vision_therapy"],
            home_base_address="Renton, WA 98057",
        ),
    )
    # Mon–Fri 9a–5:30p, Sat 9a–1p for both providers
    vp_slots = [(weekday, time(9, 0), time(17, 30)) for weekday in range(0, 5)] + [
        (5, time(9, 0), time(13, 0))
    ]
    for vp_provider_id in (VP_PROVIDER_WONG_ID, VP_PROVIDER_AMY_ID):
        await ensure_provider_availability(session, vp_provider_id, vp_slots)

    # Service catalog — prices match optometry_demo.html
    vp_services = [
        (
            VP_SERVICE_EXAM_ID,
            "Comprehensive Eye Exam",
            30,
            Decimal("200.00"),
            Decimal("200.00"),
            {"questions": ["last_exam_year", "insurance_carrier", "prescription_change", "symptoms"]},
        ),
        (
            VP_SERVICE_DRY_EYE_ID,
            "RF Dry Eye Treatment",
            30,
            Decimal("150.00"),
            Decimal("150.00"),
            {"questions": ["dry_eye_symptoms_duration", "prior_treatment", "contact_lens_wearer"]},
        ),
        (
            VP_SERVICE_CL_FIT_ID,
            "Contact Lens Fitting",
            45,
            Decimal("100.00"),
            Decimal("100.00"),
            {"questions": ["current_lens_type", "prescription_change", "comfort_issues"]},
        ),
        (
            VP_SERVICE_PEDIATRIC_ID,
            "Pediatric Eye Care",
            40,
            Decimal("200.00"),
            Decimal("200.00"),
            {"questions": ["child_age", "school_vision_concerns", "family_history", "insurance_carrier"]},
        ),
    ]
    for sid, name, duration, pmin, pmax, schema in vp_services:
        await upsert(
            session,
            ServiceCatalogItem,
            sid,
            dict(
                business_id=VISION_PLUS_ID,
                name=name,
                duration_min=duration,
                price_range_min=pmin,
                price_range_max=pmax,
                intake_schema_json=schema,
                resources_required_json=["doctor"],
            ),
        )

    # Patients
    await upsert(
        session, Customer, VP_CUSTOMER_1_ID,
        dict(business_id=VISION_PLUS_ID, name="Linda Nguyen", phone="+14255560101",
             email="lnguyen@example.com", address="510 Bellevue Way NE, Bellevue, WA 98004",
             preferences_json={"insurance": "VSP", "contact_method": "sms"}),
    )
    await upsert(
        session, Customer, VP_CUSTOMER_2_ID,
        dict(business_id=VISION_PLUS_ID, name="James Okafor", phone="+14255560202",
             email="jokafor@example.com", address="800 112th Ave NE, Bellevue, WA 98004"),
    )
    await upsert(
        session, Customer, VP_CUSTOMER_3_ID,
        dict(business_id=VISION_PLUS_ID, name="Maria Delgado", phone="+14255560303",
             email="mdelgado@example.com", address="1200 156th Ave NE, Bellevue, WA 98007",
             preferences_json={"insurance": "EyeMed"}),
    )
    await upsert(
        session, Customer, VP_CUSTOMER_4_ID,
        dict(business_id=VISION_PLUS_ID, name="Kevin Park", phone="+14255560404",
             email="kpark@example.com", address="200 106th Ave NE, Bellevue, WA 98004"),
    )

    # Leads
    await upsert(
        session, Lead, VP_LEAD_1_ID,
        dict(business_id=VISION_PLUS_ID, customer_id=VP_CUSTOMER_1_ID,
             stage="booked", service_id=VP_SERVICE_EXAM_ID, source="vapi_inbound",
             intake_json={"last_exam_year": 2023, "insurance_carrier": "VSP", "prescription_change": True},
             score=85),
    )
    await upsert(
        session, Lead, VP_LEAD_2_ID,
        dict(business_id=VISION_PLUS_ID, customer_id=VP_CUSTOMER_2_ID,
             stage="qualified", service_id=VP_SERVICE_DRY_EYE_ID, source="vapi_inbound",
             intake_json={"dry_eye_symptoms_duration": "6 months", "prior_treatment": False, "contact_lens_wearer": True},
             score=78),
    )
    await upsert(
        session, Lead, VP_LEAD_3_ID,
        dict(business_id=VISION_PLUS_ID, customer_id=VP_CUSTOMER_3_ID,
             stage="booked", service_id=VP_SERVICE_PEDIATRIC_ID, source="missed_call",
             intake_json={"child_age": 7, "school_vision_concerns": True, "insurance_carrier": "EyeMed"},
             score=90),
    )
    await upsert(
        session, Lead, VP_LEAD_4_ID,
        dict(business_id=VISION_PLUS_ID, customer_id=VP_CUSTOMER_4_ID,
             stage="new", service_id=VP_SERVICE_CL_FIT_ID, source="missed_call",
             intake_json={"current_lens_type": "soft daily", "comfort_issues": "dryness"},
             score=60),
    )

    # Upcoming bookings (2026-05-19 and 2026-05-20, morning slots PDT)
    vp_booking_1_start = datetime(2026, 5, 19, 16, 0, 0, tzinfo=timezone.utc)  # 9am PDT
    await try_upsert(
        session, Booking, VP_BOOKING_1_ID,
        dict(business_id=VISION_PLUS_ID, lead_id=VP_LEAD_1_ID, customer_id=VP_CUSTOMER_1_ID,
             service_id=VP_SERVICE_EXAM_ID, provider_id=VP_PROVIDER_WONG_ID,
             start_time=vp_booking_1_start,
             end_time=vp_booking_1_start + timedelta(minutes=30),
             status="scheduled", external_system="google_calendar", sync_status="synced"),
    )
    vp_booking_2_start = datetime(2026, 5, 20, 17, 0, 0, tzinfo=timezone.utc)  # 10am PDT
    await try_upsert(
        session, Booking, VP_BOOKING_2_ID,
        dict(business_id=VISION_PLUS_ID, lead_id=VP_LEAD_3_ID, customer_id=VP_CUSTOMER_3_ID,
             service_id=VP_SERVICE_PEDIATRIC_ID, provider_id=VP_PROVIDER_AMY_ID,
             start_time=vp_booking_2_start,
             end_time=vp_booking_2_start + timedelta(minutes=40),
             status="scheduled", external_system="google_calendar", sync_status="synced"),
    )

    # Follow-ups
    vp_reminder_due = datetime(2026, 5, 19, 15, 0, 0, tzinfo=timezone.utc)  # 1h before exam
    await upsert(
        session,
        Followup,
        VP_FOLLOWUP_REMINDER_ID,
        dict(
            business_id=VISION_PLUS_ID, lead_id=VP_LEAD_1_ID,
            trigger_type="appointment_reminder", channel="sms",
            due_at=vp_reminder_due, status="pending",
            payload_json={"message": "Reminder: your Vision Plus eye exam is tomorrow at 9am. Reply CONFIRM to confirm."},
        ),
    )
    vp_overdue_due = datetime(2026, 5, 14, 17, 0, 0, tzinfo=timezone.utc)  # 10am PDT yesterday
    await upsert(
        session,
        Followup,
        VP_FOLLOWUP_MISSED_ID,
        dict(
            business_id=VISION_PLUS_ID, lead_id=VP_LEAD_4_ID,
            trigger_type="missed_call_recovery", channel="sms",
            due_at=vp_overdue_due, status="pending",
            payload_json={"message": "Hi! We missed your call — still need help with contact lens fitting? We have same-week openings."},
        ),
    )

    _vision_plus_knowledge = [
        (
            "About Vision Plus — Doctors & Services",
            "Vision Plus Optometry is a family eye care practice at 321 Burnett Ave S Suite 100, Renton, WA 98057.\n"
            "Hours: Monday–Friday 9:00 AM – 5:30 PM, Saturday 9:00 AM – 1:00 PM, Sunday Closed.\n"
            "Phone: (425) 279-6580.\n\n"
            "Dr. Wong, O.D. — 18+ years experience. Specializes in dry eye disease (RF treatment), "
            "specialty contact lens fittings (scleral, orthokeratology, multifocal), glaucoma co-management, "
            "and myopia control. He uses advanced diagnostic imaging including OCT and digital retinal photography.\n\n"
            "Dr. Amy, O.D. — 14 years experience. Specializes in pediatric eye care, binocular vision disorders, "
            "vision therapy, amblyopia (lazy eye) treatment, strabismus evaluation, and myopia management programs "
            "to slow prescription progression in children.\n\n"
            "Services:\n"
            "- Comprehensive Eye Exam: $200, 30 min. Includes refraction, intraocular pressure, retinal health, "
            "early detection of glaucoma and macular degeneration.\n"
            "- RF Dry Eye Treatment: $150, 30 min. FDA-cleared radiofrequency therapy for meibomian gland "
            "dysfunction. Non-invasive, clinically proven to restore natural tear production.\n"
            "- Contact Lens Fitting: $100, 45 min. Soft, RGP, toric, multifocal, and specialty lenses. "
            "Includes corneal mapping for difficult prescriptions.\n"
            "- Pediatric Eye Care: $200, 40 min. Children's exams, amblyopia detection, myopia management.",
        ),
        (
            "Insurance & Booking Policies",
            "Accepted insurance plans: VSP, EyeMed, Regence BlueCross, Premera, Kaiser, "
            "Medicaid/Apple Health, Medicare, Davis Vision. Most major plans accepted.\n"
            "Patients without insurance pay out-of-pocket at the listed service rates.\n"
            "New patients: please arrive 10 minutes early to complete paperwork. Bring your insurance card and "
            "a list of current medications and eye drops.\n"
            "Cancellation policy: Please provide 24 hours notice for cancellations. Late cancellations may "
            "incur a $50 fee.\n"
            "Same-week and same-day appointments are often available — book online or call (425) 279-6580.\n"
            "We have an on-site optical dispensary with a wide selection of frames. We accept optical FSA/HSA cards.",
        ),
    ]
    for ks_name, ks_content in _vision_plus_knowledge:
        existing_ks = (
            await session.execute(
                select(KnowledgeSource).where(
                    KnowledgeSource.business_id == VISION_PLUS_ID,
                    KnowledgeSource.name == ks_name,
                ).limit(1)
            )
        ).scalars().first()
        if existing_ks is None:
            session.add(
                KnowledgeSource(
                    business_id=VISION_PLUS_ID,
                    source_type="text",
                    name=ks_name,
                    status="pending",
                    source_uri=None,
                    content=ks_content,
                )
            )
    await ensure_default_agents(session, VISION_PLUS_ID)

    # ── NuMe Aesthetics (med spa, Seattle WA) ─────────────────────────────
    await upsert(
        session,
        Business,
        NUME_BUSINESS_ID,
        dict(
            name="NuMe Aesthetics",
            timezone="America/Los_Angeles",
            vertical="med_spa",
            business_phone=None,
            plan="pilot",
            settings_json={
                **default_business_settings(),
                "address": "10564 5th Ave NE Suite 401, Seattle, WA 98125",
                "service_area_radius_miles": 15,
            },
        ),
    )

    # Owner — login as avanza.biz3@gmail.com to land in this tenant.
    await upsert_demo_user(
        session,
        pk=NUME_OWNER_ID,
        business_id=NUME_BUSINESS_ID,
        email=os.getenv("DEMO_OWNER3_EMAIL", "avansa.biz3@gmail.com"),
        auth_provider_id=os.getenv("DEMO_OWNER3_AUTH_PROVIDER_ID"),
    )

    # Providers
    await upsert(
        session,
        Provider,
        NUME_PROVIDER_FUNG_ID,
        dict(
            business_id=NUME_BUSINESS_ID,
            name="Dr. Kevin Fung",
            skills_json=[
                "injectables", "wrinkle_relaxers", "dermal_fillers",
                "xerf", "ultherapy", "lutronic_laser", "scar_revision",
            ],
            home_base_address="Seattle, WA 98125",
        ),
    )
    await upsert(
        session,
        Provider,
        NUME_PROVIDER_GLORIA_ID,
        dict(
            business_id=NUME_BUSINESS_ID,
            name="Gloria Chang",
            skills_json=[
                "injectables", "wrinkle_relaxers", "dermal_fillers",
                "prf_therapy", "medical_skincare", "skin_rejuvenation",
            ],
            home_base_address="Seattle, WA 98125",
        ),
    )
    await upsert(
        session,
        Provider,
        NUME_PROVIDER_BAILEY_ID,
        dict(
            business_id=NUME_BUSINESS_ID,
            name="Bailey Caturia",
            skills_json=[
                "laser_hair_removal", "lutronic_clarity",
                "emsculpt", "iv_therapy", "skin_rejuvenation",
            ],
            home_base_address="Seattle, WA 98125",
        ),
    )

    # Availability — Tue–Sat 9a–6p (typical med spa schedule)
    nume_slots = [(weekday, time(9, 0), time(18, 0)) for weekday in range(1, 6)]
    for nume_provider_id in (
        NUME_PROVIDER_FUNG_ID,
        NUME_PROVIDER_GLORIA_ID,
        NUME_PROVIDER_BAILEY_ID,
    ):
        await ensure_provider_availability(session, nume_provider_id, nume_slots)

    # Service catalog — mirrors numeaesthetics.com Services dropdown
    # (sid, name, duration_min, price_min, price_max, intake_schema, resources)
    nume_services = [
        # Injectables
        (
            NUME_SVC_WRINKLE_ID,
            "Wrinkle Relaxers (Botox/Dysport)",
            30,
            Decimal("12.00"),    # per-unit, displayed as $12+/unit
            Decimal("650.00"),   # typical full treatment
            {"questions": ["treatment_area", "prior_injectables", "pregnant_or_nursing", "desired_timeline"]},
            ["injector"],
        ),
        (
            NUME_SVC_FILLER_ID,
            "Dermal Fillers",
            45,
            Decimal("650.00"),
            Decimal("1200.00"),
            {"questions": ["treatment_area", "prior_fillers", "pregnant_or_nursing", "event_date"]},
            ["injector"],
        ),
        (
            NUME_SVC_PRF_ID,
            "PRF Therapy (Face)",
            60,
            Decimal("650.00"),
            Decimal("1500.00"),
            {"questions": ["primary_concern", "prior_treatments", "current_medications"]},
            ["injector"],
        ),
        (
            NUME_SVC_FAT_CHIN_ID,
            "Fat / Chin Reduction (Kybella)",
            30,
            Decimal("600.00"),
            Decimal("1200.00"),
            {"questions": ["treatment_area", "prior_treatments", "pregnant_or_nursing"]},
            ["injector"],
        ),
        # Face — Skin Tightening
        (
            NUME_SVC_XERF_ID,
            "Xerf Structural Skin Tightening",
            60,
            Decimal("1500.00"),
            Decimal("4500.00"),
            {"questions": ["treatment_area", "skin_concerns", "prior_treatments"]},
            ["provider"],
        ),
        (
            NUME_SVC_ULTHERAPY_ID,
            "Ultherapy",
            90,
            Decimal("2500.00"),
            Decimal("5500.00"),
            {"questions": ["treatment_area", "skin_concerns", "prior_treatments"]},
            ["provider"],
        ),
        # Face — Lutronic family
        (
            NUME_SVC_LUTRONIC_ULTRA_ID,
            "Lutronic ULTRA Laser Resurfacing",
            75,
            Decimal("750.00"),
            Decimal("2500.00"),
            {"questions": ["skin_concerns", "skin_type", "recent_sun_exposure", "isotretinoin_history"]},
            ["provider", "laser_room"],
        ),
        (
            NUME_SVC_LUTRONIC_GENIUS_ID,
            "Lutronic GENIUS RF Microneedling",
            60,
            Decimal("750.00"),
            Decimal("1800.00"),
            {"questions": ["skin_concerns", "scarring", "prior_microneedling"]},
            ["provider", "treatment_room"],
        ),
        (
            NUME_SVC_LUTRONIC_CLARITY_ID,
            "Lutronic Clarity II Laser",
            60,
            Decimal("400.00"),
            Decimal("1200.00"),
            {"questions": ["treatment_goal", "skin_type", "recent_sun_exposure", "prior_laser_treatments"]},
            ["provider", "laser_room"],
        ),
        # Face — Skin
        (
            NUME_SVC_SKIN_REJUV_ID,
            "Skin Rejuvenation",
            60,
            Decimal("250.00"),
            Decimal("750.00"),
            {"questions": ["skin_concerns", "skin_type", "current_routine"]},
            ["provider"],
        ),
        (
            NUME_SVC_SCAR_REVISION_ID,
            "Skin Resurfacing / Scar Revision",
            60,
            Decimal("450.00"),
            Decimal("1800.00"),
            {"questions": ["scar_type", "scar_age", "prior_treatments", "skin_type"]},
            ["provider"],
        ),
        (
            NUME_SVC_MEDICAL_SKIN_ID,
            "Medical-Grade Skin Care Consult",
            30,
            Decimal("0.00"),
            Decimal("150.00"),
            {"questions": ["skin_concerns", "current_products", "sensitivity"]},
            ["provider"],
        ),
        # Body
        (
            NUME_SVC_EMSCULPT_ID,
            "EMSCULPT® Body Contouring",
            30,
            Decimal("750.00"),
            Decimal("4000.00"),
            {"questions": ["treatment_area", "fitness_level", "pregnant_or_nursing", "metal_implants"]},
            ["technician"],
        ),
        (
            NUME_SVC_LASER_HAIR_ID,
            "Laser Hair Removal",
            45,
            Decimal("100.00"),
            Decimal("600.00"),
            {"questions": ["treatment_area", "skin_type", "hair_color", "recent_sun_exposure"]},
            ["technician", "laser_room"],
        ),
        # Hair
        (
            NUME_SVC_HAIR_RESTORE_ID,
            "Hair Restoration (PRF)",
            60,
            Decimal("800.00"),
            Decimal("2400.00"),
            {"questions": ["hair_loss_pattern", "duration", "prior_treatments", "current_medications"]},
            ["provider"],
        ),
        # Wellness
        (
            NUME_SVC_IV_THERAPY_ID,
            "IV Therapy",
            45,
            Decimal("150.00"),
            Decimal("350.00"),
            {"questions": ["primary_goal", "allergies", "current_medications"]},
            ["nurse"],
        ),
    ]
    for sid, name, duration, pmin, pmax, schema, resources in nume_services:
        await upsert(
            session,
            ServiceCatalogItem,
            sid,
            dict(
                business_id=NUME_BUSINESS_ID,
                name=name,
                duration_min=duration,
                price_range_min=pmin,
                price_range_max=pmax,
                intake_schema_json=schema,
                resources_required_json=resources,
            ),
        )

    _nume_knowledge = [
        (
            "About NuMe Aesthetics — Providers & Services",
            "NuMe Aesthetics is a medical aesthetics clinic in North Seattle specializing in "
            "nonsurgical, noninvasive cosmetic and skin care procedures. Located at "
            "10564 5th Ave NE Suite 401, Seattle, WA 98125.\n"
            "Hours: Tuesday–Saturday 9:00 AM – 6:00 PM. Closed Sunday and Monday.\n\n"
            "Providers:\n"
            "- Dr. Kevin Fung, MD — Medical Director. Performs Xerf Structural Skin Tightening, "
            "Ultherapy, advanced injectables, and complex aesthetic procedures. Known for a "
            "personable, knowledgeable approach that puts nervous patients at ease.\n"
            "- Gloria Chang — Master Injector. Specializes in wrinkle relaxers, dermal fillers, "
            "and PRF therapy. Celebrated for an artistic eye that brings out natural beauty rather "
            "than masking it. Every treatment is customized and thoughtful.\n"
            "- Bailey Caturia — Laser & Aesthetics Specialist. Expert in laser hair removal, "
            "Lutronic Clarity II treatments, EMSCULPT body contouring, and IV therapy. Patients "
            "describe her technique as efficient yet very gentle, especially on sensitive areas.\n\n"
            "Service categories:\n"
            "FACE — Skin Tightening (Xerf, Ultherapy), Skin Resurfacing & Scar Revision, "
            "Skin Rejuvenation, Medical-Grade Skin Care, Lutronic ULTRA Laser Resurfacing, "
            "Lutronic GENIUS RF Microneedling, Lutronic Clarity II Laser.\n"
            "INJECTABLES — Wrinkle Relaxers (Botox/Dysport), Dermal Fillers, PRF Therapy, "
            "Fat/Chin Reduction (Kybella).\n"
            "BODY — EMSCULPT® Body Contouring, Laser Hair Removal.\n"
            "HAIR — Hair Restoration (PRF).\n"
            "WELLNESS — IV Therapy.",
        ),
        (
            "Pricing, Consultations & Policies",
            "Most new patients start with a complimentary consultation to discuss goals and build "
            "a customized treatment plan.\n\n"
            "Pricing overview (starting prices, vary by area and complexity):\n"
            "- Wrinkle Relaxers: $12+/unit; typical full treatment $300–$650.\n"
            "- Dermal Fillers: $650–$1,200 per syringe.\n"
            "- PRF Therapy (face): $650–$1,500 per session.\n"
            "- Kybella (chin reduction): $600–$1,200 per session, 2–3 sessions typical.\n"
            "- Xerf Skin Tightening: starts at $1,500; full-face package $3,500–$4,500.\n"
            "- Ultherapy: $2,500–$5,500 depending on area.\n"
            "- Lutronic ULTRA / GENIUS / Clarity II laser: $400–$2,500 per session.\n"
            "- Skin Rejuvenation: $250–$750.\n"
            "- EMSCULPT: $750/session, package of 4 from $3,000.\n"
            "- Laser Hair Removal: $100–$600 depending on area; packages available.\n"
            "- Hair Restoration (PRF): $800/session, package of 3 typical.\n"
            "- IV Therapy: $150–$350 depending on infusion.\n\n"
            "Policies:\n"
            "- 24-hour cancellation notice required. Late cancellations charged 50% of service.\n"
            "- Pregnant or nursing patients: please disclose at booking; some treatments "
            "(injectables, lasers, RF) are contraindicated.\n"
            "- Recent sun exposure (within 2 weeks) is a contraindication for most laser treatments.\n"
            "- Isotretinoin (Accutane) use within the past 6 months excludes patients from most "
            "resurfacing lasers.\n"
            "- Payment: Visa, Mastercard, Amex, HSA/FSA. CareCredit financing available.\n"
            "- Parking: free on-site lot at the 10564 5th Ave NE building.",
        ),
    ]
    for ks_name, ks_content in _nume_knowledge:
        existing_ks = (
            await session.execute(
                select(KnowledgeSource).where(
                    KnowledgeSource.business_id == NUME_BUSINESS_ID,
                    KnowledgeSource.name == ks_name,
                ).limit(1)
            )
        ).scalars().first()
        if existing_ks is None:
            session.add(
                KnowledgeSource(
                    business_id=NUME_BUSINESS_ID,
                    source_type="text",
                    name=ks_name,
                    status="pending",
                    source_uri=None,
                    content=ks_content,
                )
            )
    await ensure_default_agents(session, NUME_BUSINESS_ID)

    print("✓ seeded Mike's HVAC")
    print(f"   business_id:        {BUSINESS_ID}")
    print(f"   owner_id:           {OWNER_ID}")
    print(f"✓ seeded Glow Med Spa")
    print(f"   business_id:        {GLOW_MED_SPA_BUSINESS_ID}")
    print(f"✓ seeded Smith & Partners")
    print(f"   business_id:        {SMITH_PARTNERS_BUSINESS_ID}")
    print(f"   admin_user_id:      {ADMIN_USER_ID} (david@avansa.ai)")
    print(f"✓ seeded Vision Plus Optometry")
    print(f"   business_id:        {VISION_PLUS_ID}")
    print(f"   owner_id:           {VP_OWNER_ID}")
    print(f"   widget data-business-id matches: {VISION_PLUS_ID}")
    print(f"✓ seeded NuMe Aesthetics")
    print(f"   business_id:        {NUME_BUSINESS_ID}")
    print(f"   owner_id:           {NUME_OWNER_ID}")
    print(f"   widget data-business-id matches: {NUME_BUSINESS_ID}")


async def main() -> None:
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await seed(session)

    # Ingest all pending knowledge sources created by seed.
    # Each source gets its own session, same as the API BackgroundTask pattern.
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(KnowledgeSource).where(KnowledgeSource.status == "pending")
        )
        pending = result.scalars().all()

    if pending:
        print(f"\nIndexing {len(pending)} knowledge source(s)…")
        for src in pending:
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    await ingest_source(src.id, session)
            print(f"  ✓ {src.name}")
        print("Done indexing.")


if __name__ == "__main__":
    asyncio.run(main())
