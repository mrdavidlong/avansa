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

router = APIRouter()

# Sources that represent AI-recovered leads (missed-call, Vapi inbound)
_RECOVERY_SOURCES = ("missed_call", "vapi", "vapi_inbound")


@router.get("", response_model=OverviewResponse)
async def get_overview(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OverviewResponse:
    bid = user.business_id
    now = datetime.now(tz=timezone.utc)
    week_ago = now - timedelta(days=7)

    # Compute today's UTC window using the business's local timezone.
    biz = await db.get(Business, bid)
    tz = ZoneInfo((biz.timezone if biz else None) or "America/Los_Angeles")
    today_local = datetime.now(tz).date()
    today_start = datetime(today_local.year, today_local.month, today_local.day, tzinfo=tz).astimezone(timezone.utc)
    today_end = today_start + timedelta(days=1)

    # ── Recovered leads ──────────────────────────────────────────────────────
    recovered_total: int = (
        await db.execute(
            select(func.count()).where(
                Lead.business_id == bid,
                Lead.source.in_(_RECOVERY_SOURCES),
            )
        )
    ).scalar_one()

    recovered_this_week: int = (
        await db.execute(
            select(func.count()).where(
                Lead.business_id == bid,
                Lead.source.in_(_RECOVERY_SOURCES),
                Lead.created_at >= week_ago,
            )
        )
    ).scalar_one()

    # ── Bookings today ───────────────────────────────────────────────────────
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

    # ── Follow-ups ───────────────────────────────────────────────────────────
    followups_pending: int = (
        await db.execute(
            select(func.count()).where(
                Followup.business_id == bid,
                Followup.status == "pending",
            )
        )
    ).scalar_one()

    followups_overdue: int = (
        await db.execute(
            select(func.count()).where(
                Followup.business_id == bid,
                Followup.status == "pending",
                Followup.due_at < now,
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

    for b in recent_bookings:
        cname = b.customer_name or "Unknown"
        sname = b.service_name or "service"
        start_local = b.start_time.astimezone(tz)
        # e.g. "Thu 2:00 PM"
        hour = start_local.hour % 12 or 12
        ampm = "AM" if start_local.hour < 12 else "PM"
        day_str = f"{start_local.strftime('%a')} {hour}:{start_local.strftime('%M')} {ampm}"
        activity.append(
            ActivityItem(
                kind="booking",
                text=f"Booked: {cname} — {sname}, {day_str}",
                occurred_at=b.created_at,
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
                )
            )
        else:
            activity.append(
                ActivityItem(
                    kind="lead",
                    text=f"New lead: {cname} — {sname}",
                    occurred_at=lead.created_at,
                )
            )

    activity.sort(key=lambda a: a.occurred_at, reverse=True)

    return OverviewResponse(
        recovered_leads_total=recovered_total,
        recovered_leads_this_week=recovered_this_week,
        bookings_today=len(bookings_today_rows),
        bookings_from_recovery_today=bookings_from_recovery_today,
        followups_pending=followups_pending,
        followups_overdue=followups_overdue,
        sync_errors=sync_errors,
        recent_activity=activity[:6],
    )
