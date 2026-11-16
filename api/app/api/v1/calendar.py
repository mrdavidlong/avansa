"""Calendar view endpoint: bookings plus the owner's Google Calendar events.

Backs the dashboard's /calendar page. Bookings come from our DB; when Google
Calendar is connected, the owner's other events on that calendar come along
read-only, so the owner sees why a time is busy. Avansa never edits or
deletes those events: changing them is Google's job (PRD §11, trust first).
"""

from datetime import UTC, date, datetime, time, timedelta

import pytz
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.adapters.booking.google_calendar import (
    GoogleCalendarReadError,
    list_google_calendar_items,
)
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Booking, Business
from app.schemas import (
    BookingRead,
    CalendarGoogleEvent,
    CalendarGoogleSection,
    CalendarRead,
)

router = APIRouter()

# Widest range one request may cover, in days. Six weeks fits a month grid
# (with leading/trailing days) and keeps the Google read to a few pages.
MAX_RANGE_DAYS = 42

# Shown when Google refused our credentials; reconnecting is the fix.
RECONNECT_MESSAGE = (
    "Google Calendar needs reconnecting. Reconnect it in Settings → Appointment Booking."
)
# Shown for any other Google failure (outage, rate limit).
RETRY_MESSAGE = "Couldn't load your Google Calendar events right now. Refresh to try again."


@router.get("", response_model=CalendarRead)
async def get_calendar(
    start_date: date,
    end_date: date,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CalendarRead:
    """Bookings and Google Calendar events for a range of days in the business's timezone.

    Args:
        start_date: First day to show (YYYY-MM-DD, business-local).
        end_date: Last day to show, inclusive. At most `MAX_RANGE_DAYS` days
            after start_date counting both ends.

    Returns:
        The business's non-cancelled bookings that overlap the range (with
        customer/service/technician filled in), and a Google section whose
        status is "not_connected", "ok", or "error" with an owner-facing
        message. A Google failure never fails the whole request: bookings
        still come back.

    Raises:
        HTTPException 400: end_date is before start_date, or the range is
            wider than `MAX_RANGE_DAYS`.
    """
    day_count = (end_date - start_date).days + 1
    if day_count < 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "end_date must be on or after start_date")
    if day_count > MAX_RANGE_DAYS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"A calendar range can cover at most {MAX_RANGE_DAYS} days"
        )

    business = await db.get(Business, user.business_id)
    tz_name = business.timezone if business and business.timezone else "America/Los_Angeles"
    tz = pytz.timezone(tz_name)
    # Midnight in the business's timezone, so a day column holds exactly that
    # local day even across a DST change.
    range_start = tz.localize(datetime.combine(start_date, time.min)).astimezone(UTC)
    range_end = tz.localize(datetime.combine(end_date + timedelta(days=1), time.min)).astimezone(
        UTC
    )

    bookings = (
        await db.scalars(
            select(Booking)
            .where(
                Booking.business_id == user.business_id,
                Booking.status != "cancelled",
                Booking.start_time < range_end,
                Booking.end_time > range_start,
            )
            .options(
                selectinload(Booking.business),
                selectinload(Booking.customer),
                selectinload(Booking.service),
                selectinload(Booking.provider),
            )
            .order_by(Booking.start_time.asc())
        )
    ).all()

    try:
        items = await list_google_calendar_items(db, user.business_id, range_start, range_end, tz)
    except GoogleCalendarReadError as exc:
        google = CalendarGoogleSection(
            status="error", error=RECONNECT_MESSAGE if exc.needs_reconnect else RETRY_MESSAGE
        )
    else:
        if items is None:
            google = CalendarGoogleSection(status="not_connected")
        else:
            google = CalendarGoogleSection(
                status="ok",
                events=[
                    CalendarGoogleEvent(
                        id=item.id,
                        title=item.title,
                        start=item.start,
                        end=item.end,
                        all_day=item.all_day,
                        busy=item.busy,
                        html_link=item.html_link,
                    )
                    for item in items
                ],
            )

    return CalendarRead(
        timezone=tz_name,
        start=range_start,
        end=range_end,
        bookings=[BookingRead.model_validate(booking) for booking in bookings],
        google=google,
    )
