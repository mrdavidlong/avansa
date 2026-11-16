"""Overview endpoint — aggregated KPIs for the owner dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Booking, Business, Followup, Lead
from app.schemas import ActivityItem, OverviewResponse
from app.services.contacts import QUOTE_FOLLOW_UP_AFTER

router = APIRouter()

# Sources that represent AI-recovered leads (missed-call, Vapi inbound)
_RECOVERY_SOURCES = ("missed_call", "vapi", "vapi_inbound")

# Average ticket value used to estimate recovered revenue.
AVG_TICKET_USD = 450


@router.get("", response_model=OverviewResponse)
async def get_overview(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OverviewResponse:
    bid = user.business_id
    now = datetime.now(tz=timezone.utc)
    thirty_days_ago = now - timedelta(days=30)

    # Compute today's UTC window using the business's local timezone.
    biz = await db.get(Business, bid)
    tz = ZoneInfo((biz.timezone if biz else None) or "America/Los_Angeles")
    today_local = datetime.now(tz).date()
    today_start = datetime(today_local.year, today_local.month, today_local.day, tzinfo=tz).astimezone(timezone.utc)
    today_end = today_start + timedelta(days=1)

    # ── Total leads (all sources) ────────────────────────────────────────────
    total_leads: int = (
        await db.execute(
            select(func.count()).where(Lead.business_id == bid)
        )
    ).scalar_one()

    leads_last_30d: int = (
        await db.execute(
            select(func.count()).where(
                Lead.business_id == bid,
                Lead.created_at >= thirty_days_ago,
            )
        )
    ).scalar_one()

    # ── Recovered leads (for revenue estimate) ───────────────────────────────
    recovered_total: int = (
        await db.execute(
            select(func.count()).where(
                Lead.business_id == bid,
                Lead.source.in_(_RECOVERY_SOURCES),
            )
        )
    ).scalar_one()

    recovered_30d: int = (
        await db.execute(
            select(func.count()).where(
                Lead.business_id == bid,
                Lead.source.in_(_RECOVERY_SOURCES),
                Lead.created_at >= thirty_days_ago,
            )
        )
    ).scalar_one()

    # ── Bookings ─────────────────────────────────────────────────────────────
    bookings_today_rows = list(
        (
            await db.execute(
                select(Booking)
                .where(
                    Booking.business_id == bid,
                    Booking.start_time >= today_start,
                    Booking.start_time < today_end,
                    Booking.status == "scheduled",
                )
                .options(selectinload(Booking.customer), selectinload(Booking.service))
            )
        ).scalars().all()
    )

    bookings_total: int = (
        await db.execute(
            select(func.count()).where(
                Booking.business_id == bid,
                Booking.status.in_(["scheduled", "completed"]),
            )
        )
    ).scalar_one()

    bookings_last_30d: int = (
        await db.execute(
            select(func.count()).where(
                Booking.business_id == bid,
                Booking.created_at >= thirty_days_ago,
                Booking.status.in_(["scheduled", "completed"]),
            )
        )
    ).scalar_one()

    bookings_future: int = (
        await db.execute(
            select(func.count()).where(
                Booking.business_id == bid,
                Booking.start_time > now,
                Booking.status == "scheduled",
            )
        )
    ).scalar_one()

    # Which of today's bookings trace back to a recovery lead?
    recovery_lead_ids: set = set(
        row[0]
        for row in (
            await db.execute(
                select(Lead.id).where(
                    Lead.business_id == bid,
                    Lead.source.in_(_RECOVERY_SOURCES),
                )
            )
        ).all()
    )
    bookings_from_recovery_today = sum(
        1 for b in bookings_today_rows if b.lead_id and b.lead_id in recovery_lead_ids
    )

    # ── Follow-ups overdue ───────────────────────────────────────────────────
    followups_overdue: int = (
        await db.execute(
            select(func.count()).where(
                Followup.business_id == bid,
                Followup.status == "pending",
                Followup.due_at < now,
            )
        )
    ).scalar_one()

    # ── Lead outcomes (owner taps, Contacts M3) ──────────────────────────────
    # Jobs the owner marked done in the last 30 days: the real conversion number,
    # since most jobs never touch our calendar.
    jobs_completed_30d: int = (
        await db.execute(
            select(func.count()).where(
                Lead.business_id == bid,
                Lead.stage == "completed",
                Lead.stage_changed_at >= thirty_days_ago,
            )
        )
    ).scalar_one()
    # Quotes with no answer for QUOTE_FOLLOW_UP_AFTER: worth a follow-up call.
    quotes_waiting: int = (
        await db.execute(
            select(func.count()).where(
                Lead.business_id == bid,
                Lead.stage == "quoted",
                Lead.stage_changed_at < now - QUOTE_FOLLOW_UP_AFTER,
            )
        )
    ).scalar_one()

    # ── Sync errors ──────────────────────────────────────────────────────────
    sync_errors: int = (
        await db.execute(
            select(func.count()).where(
                Booking.business_id == bid,
                Booking.sync_status == "error",
            )
        )
    ).scalar_one()

    # ── Recent activity (last 6 events across bookings + leads) ─────────────
    recent_bookings = list(
        (
            await db.execute(
                select(Booking)
                .where(Booking.business_id == bid)
                .options(selectinload(Booking.customer), selectinload(Booking.service))
                .order_by(Booking.created_at.desc())
                .limit(3)
            )
        ).scalars().all()
    )

    recent_leads = list(
        (
            await db.execute(
                select(Lead)
                .where(Lead.business_id == bid)
                .options(selectinload(Lead.customer), selectinload(Lead.service))
                .order_by(Lead.created_at.desc())
                .limit(3)
            )
        ).scalars().all()
    )

    activity: list[ActivityItem] = []

    # Build a lead_id → stage lookup from the recent leads we already fetched,
    # plus any leads linked to recent bookings so booking items get stage too.
    lead_stage_map: dict = {lead.id: lead.stage for lead in recent_leads}
    for b in recent_bookings:
        if b.lead_id and b.lead_id not in lead_stage_map and b.lead_id:
            linked_lead = await db.get(Lead, b.lead_id)
            if linked_lead:
                lead_stage_map[b.lead_id] = linked_lead.stage

    for b in recent_bookings:
        cname = b.customer_name or "Unknown"
        sname = b.service_name or "service"
        start_local = b.start_time.astimezone(tz)
        hour = start_local.hour % 12 or 12
        ampm = "AM" if start_local.hour < 12 else "PM"
        day_str = f"{start_local.strftime('%a')} {hour}:{start_local.strftime('%M')} {ampm}"
        activity.append(
            ActivityItem(
                kind="booking",
                text=f"Booked: {cname} — {sname}, {day_str}",
                occurred_at=b.created_at,
                lead_id=b.lead_id,
                booking_id=b.id,
                lead_stage=lead_stage_map.get(b.lead_id) if b.lead_id else None,
            )
        )

    for lead in recent_leads:
        cname = (lead.customer.name if lead.customer else None) or "Unknown"
        sname = lead.service_name or "service"
        if lead.source in _RECOVERY_SOURCES:
            activity.append(
                ActivityItem(
                    kind="recovery",
                    text=f"Recovered: {cname} — missed call → {sname}",
                    occurred_at=lead.created_at,
                    lead_id=lead.id,
                    lead_stage=lead.stage,
                )
            )
        else:
            activity.append(
                ActivityItem(
                    kind="lead",
                    text=f"New lead: {cname} — {sname}",
                    occurred_at=lead.created_at,
                    lead_id=lead.id,
                    lead_stage=lead.stage,
                )
            )

    activity.sort(key=lambda a: a.occurred_at, reverse=True)

    return OverviewResponse(
        total_leads=total_leads,
        leads_last_30d=leads_last_30d,
        bookings_total=bookings_total,
        bookings_last_30d=bookings_last_30d,
        bookings_future=bookings_future,
        bookings_today=len(bookings_today_rows),
        recovered_revenue_total=recovered_total * AVG_TICKET_USD,
        recovered_revenue_30d=recovered_30d * AVG_TICKET_USD,
        followups_overdue=followups_overdue,
        sync_errors=sync_errors,
        jobs_completed_30d=jobs_completed_30d,
        quotes_waiting=quotes_waiting,
        bookings_from_recovery_today=bookings_from_recovery_today,
        recent_activity=activity[:6],
    )
