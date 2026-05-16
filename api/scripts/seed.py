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
    Followup,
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

# Vision Pro Optometry (Bellevue, WA) — business ID must match optometry_demo.html widget
VISION_PRO_ID           = UUID("22222222-2222-2222-2222-222222222224")
VP_PROVIDER_WONG_ID      = UUID("33333333-3333-3333-3333-333333333336")
VP_PROVIDER_LEE_ID       = UUID("33333333-3333-3333-3333-333333333337")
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


async def upsert(session: AsyncSession, model, pk_value, defaults: dict):
    """Get-or-create by primary key. Returns the row."""
    obj = await session.get(model, pk_value)
    if obj is None:
        obj = model(id=pk_value, **defaults)
        session.add(obj)
        await session.flush()
    return obj


async def try_upsert(session: AsyncSession, model, pk_value, defaults: dict):
    """Upsert inside a savepoint; silently skips on any constraint violation."""
    try:
        async with session.begin_nested():
            await upsert(session, model, pk_value, defaults)
    except Exception:
        pass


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
                "vapi_phone_number": "(425) 555-0199",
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
    async with session.begin_nested():
        session.add(
            Followup(
                business_id=BUSINESS_ID,
                lead_id=LEAD_D_ID,
                trigger_type="missed_call_recovery",
                channel="sms",
                due_at=yesterday_10am,
                status="pending",
                payload_json={"message": "Hi! We missed your call — still need help with your furnace?"},
            )
        )
    async with session.begin_nested():
        session.add(
            Followup(
                business_id=BUSINESS_ID,
                lead_id=LEAD_A_ID,
                trigger_type="quote_followup",
                channel="sms",
                due_at=today_2pm_utc,
                status="pending",
                payload_json={"message": "Following up on your AC tune-up quote — any questions?"},
            )
        )
    async with session.begin_nested():
        session.add(
            Followup(
                business_id=BUSINESS_ID,
                trigger_type="appointment_reminder",
                channel="sms",
                due_at=today_10am_utc - timedelta(hours=1),  # 1h before appointment
                status="pending",
                payload_json={"message": "Reminder: Mike's HVAC arrives today at 10am for your AC tune-up."},
            )
        )

    # ── Knowledge sources ──────────────────────────────────────────────────
    for ks_name in ("Service area & dispatch rules", "Pricing sheet — 2026"):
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
                )
            )

    # ── Agents (default config for a new business) ─────────────────────────
    for agent_type in ("concierge", "qualification", "booking", "followup"):
        existing_agent = (
            await session.execute(
                select(Agent).where(Agent.business_id == BUSINESS_ID, Agent.type == agent_type)
            )
        ).scalar_one_or_none()
        if existing_agent is None:
            session.add(
                Agent(
                    business_id=BUSINESS_ID,
                    type=agent_type,
                    instructions=None,
                    opening_message=None,
                    use_knowledge=True,
                    tone="friendly_concise",
                    voice_agent_enabled=True,
                )
            )

    # ── Vision Pro Optometry ──────────────────────────────────────────────
    await upsert(
        session,
        Business,
        VISION_PRO_ID,
        dict(
            name="Vision Pro",
            timezone="America/Los_Angeles",
            vertical="optometry",
            business_phone="+14252289900",
            plan="pilot",
            settings_json={
                **default_business_settings(),
                "address": "Bellevue, WA",
                "service_area_radius_miles": 10,
                "vapi_phone_number": "(425) 228-9901",
            },
        ),
    )

    # Providers (Dr. Wong and Dr. Amy)
    await upsert(
        session,
        Provider,
        VP_PROVIDER_WONG_ID,
        dict(
            business_id=VISION_PRO_ID,
            name="Dr. Wong",
            skills_json=["comprehensive_exam", "dry_eye", "specialty_contacts", "glaucoma"],
            home_base_address="Bellevue, WA",
        ),
    )
    await upsert(
        session,
        Provider,
        VP_PROVIDER_LEE_ID,
        dict(
            business_id=VISION_PRO_ID,
            name="Dr. Lee",
            skills_json=["comprehensive_exam", "pediatric_eye_care", "vision_therapy"],
            home_base_address="Bellevue, WA",
        ),
    )
    # Mon–Fri 9a–5:30p, Sat 9a–1p for both providers
    for vp_provider_id in (VP_PROVIDER_WONG_ID, VP_PROVIDER_LEE_ID):
        for weekday in range(0, 5):  # Mon–Fri
            session.add(
                ProviderAvailability(
                    provider_id=vp_provider_id,
                    weekday=weekday,
                    start_time=time(9, 0),
                    end_time=time(17, 30),
                )
            )
        session.add(
            ProviderAvailability(
                provider_id=vp_provider_id,
                weekday=5,  # Sat
                start_time=time(9, 0),
                end_time=time(13, 0),
            )
        )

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
                business_id=VISION_PRO_ID,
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
        dict(business_id=VISION_PRO_ID, name="Linda Nguyen", phone="+14255560101",
             email="lnguyen@example.com", address="510 Bellevue Way NE, Bellevue, WA 98004",
             preferences_json={"insurance": "VSP", "contact_method": "sms"}),
    )
    await upsert(
        session, Customer, VP_CUSTOMER_2_ID,
        dict(business_id=VISION_PRO_ID, name="James Okafor", phone="+14255560202",
             email="jokafor@example.com", address="800 112th Ave NE, Bellevue, WA 98004"),
    )
    await upsert(
        session, Customer, VP_CUSTOMER_3_ID,
        dict(business_id=VISION_PRO_ID, name="Maria Delgado", phone="+14255560303",
             email="mdelgado@example.com", address="1200 156th Ave NE, Bellevue, WA 98007",
             preferences_json={"insurance": "EyeMed"}),
    )
    await upsert(
        session, Customer, VP_CUSTOMER_4_ID,
        dict(business_id=VISION_PRO_ID, name="Kevin Park", phone="+14255560404",
             email="kpark@example.com", address="200 106th Ave NE, Bellevue, WA 98004"),
    )

    # Leads
    await upsert(
        session, Lead, VP_LEAD_1_ID,
        dict(business_id=VISION_PRO_ID, customer_id=VP_CUSTOMER_1_ID,
             stage="booked", service_id=VP_SERVICE_EXAM_ID, source="vapi_inbound",
             intake_json={"last_exam_year": 2023, "insurance_carrier": "VSP", "prescription_change": True},
             score=85),
    )
    await upsert(
        session, Lead, VP_LEAD_2_ID,
        dict(business_id=VISION_PRO_ID, customer_id=VP_CUSTOMER_2_ID,
             stage="qualified", service_id=VP_SERVICE_DRY_EYE_ID, source="vapi_inbound",
             intake_json={"dry_eye_symptoms_duration": "6 months", "prior_treatment": False, "contact_lens_wearer": True},
             score=78),
    )
    await upsert(
        session, Lead, VP_LEAD_3_ID,
        dict(business_id=VISION_PRO_ID, customer_id=VP_CUSTOMER_3_ID,
             stage="booked", service_id=VP_SERVICE_PEDIATRIC_ID, source="missed_call",
             intake_json={"child_age": 7, "school_vision_concerns": True, "insurance_carrier": "EyeMed"},
             score=90),
    )
    await upsert(
        session, Lead, VP_LEAD_4_ID,
        dict(business_id=VISION_PRO_ID, customer_id=VP_CUSTOMER_4_ID,
             stage="new", service_id=VP_SERVICE_CL_FIT_ID, source="missed_call",
             intake_json={"current_lens_type": "soft daily", "comfort_issues": "dryness"},
             score=60),
    )

    # Upcoming bookings (2026-05-19 and 2026-05-20, morning slots PDT)
    vp_booking_1_start = datetime(2026, 5, 19, 16, 0, 0, tzinfo=timezone.utc)  # 9am PDT
    await try_upsert(
        session, Booking, VP_BOOKING_1_ID,
        dict(business_id=VISION_PRO_ID, lead_id=VP_LEAD_1_ID, customer_id=VP_CUSTOMER_1_ID,
             service_id=VP_SERVICE_EXAM_ID, provider_id=VP_PROVIDER_WONG_ID,
             start_time=vp_booking_1_start,
             end_time=vp_booking_1_start + timedelta(minutes=30),
             status="scheduled", external_system="google_calendar", sync_status="synced"),
    )
    vp_booking_2_start = datetime(2026, 5, 20, 17, 0, 0, tzinfo=timezone.utc)  # 10am PDT
    await try_upsert(
        session, Booking, VP_BOOKING_2_ID,
        dict(business_id=VISION_PRO_ID, lead_id=VP_LEAD_3_ID, customer_id=VP_CUSTOMER_3_ID,
             service_id=VP_SERVICE_PEDIATRIC_ID, provider_id=VP_PROVIDER_LEE_ID,
             start_time=vp_booking_2_start,
             end_time=vp_booking_2_start + timedelta(minutes=40),
             status="scheduled", external_system="google_calendar", sync_status="synced"),
    )

    # Follow-ups
    vp_reminder_due = datetime(2026, 5, 19, 15, 0, 0, tzinfo=timezone.utc)  # 1h before exam
    async with session.begin_nested():
        session.add(Followup(
            business_id=VISION_PRO_ID, lead_id=VP_LEAD_1_ID,
            trigger_type="appointment_reminder", channel="sms",
            due_at=vp_reminder_due, status="pending",
            payload_json={"message": "Reminder: your Vision Pro eye exam is tomorrow at 9am. Reply CONFIRM to confirm."},
        ))
    vp_overdue_due = datetime(2026, 5, 14, 17, 0, 0, tzinfo=timezone.utc)  # 10am PDT yesterday
    async with session.begin_nested():
        session.add(Followup(
            business_id=VISION_PRO_ID, lead_id=VP_LEAD_4_ID,
            trigger_type="missed_call_recovery", channel="sms",
            due_at=vp_overdue_due, status="pending",
            payload_json={"message": "Hi! We missed your call — still need help with contact lens fitting? We have same-week openings."},
        ))

    # Agents
    for agent_type in ("concierge", "qualification", "booking", "followup"):
        existing_vp_agent = (
            await session.execute(
                select(Agent).where(Agent.business_id == VISION_PRO_ID, Agent.type == agent_type)
            )
        ).scalar_one_or_none()
        if existing_vp_agent is None:
            session.add(Agent(
                business_id=VISION_PRO_ID,
                type=agent_type,
                instructions=None,
                opening_message=None,
                use_knowledge=True,
                tone="friendly_concise",
                voice_agent_enabled=True,
            ))

    print("✓ seeded Mike's HVAC")
    print(f"   business_id:        {BUSINESS_ID}")
    print(f"   owner_id:           {OWNER_ID}")
    print(f"   second_business_id: {SECOND_BUSINESS_ID} (Glow Med Spa)")
    print(f"   admin_user_id:      {ADMIN_USER_ID} (david@avansa.ai)")
    print(f"✓ seeded Vision Pro Optometry")
    print(f"   business_id:        {VISION_PRO_ID}")
    print(f"   widget data-business-id matches: {VISION_PRO_ID}")


async def main() -> None:
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await seed(session)


if __name__ == "__main__":
    asyncio.run(main())
