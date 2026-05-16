"""Selects the right BookingAdapter for a business.

Checks whether the business has an active Integration row for google_calendar.
If yes → GoogleCalendarAdapter. Otherwise → NativeCalendarAdapter.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.booking.base import BookingAdapter
from app.adapters.booking.native import NativeCalendarAdapter
from app.models import Integration


async def get_booking_adapter(session: AsyncSession, business_id: UUID) -> BookingAdapter:
    integration = await session.scalar(
        select(Integration).where(
            Integration.business_id == business_id,
            Integration.provider == "google_calendar",
        )
    )
    if integration is not None:
        from app.adapters.booking.google_calendar import GoogleCalendarAdapter
        return GoogleCalendarAdapter(session, business_id, integration)
    return NativeCalendarAdapter(session, business_id)
