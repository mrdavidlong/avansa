"""Selects the right BookingAdapter for a business.

Reads `businesses.settings_json.booking_adapter`. Defaults to "native".
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.booking.base import BookingAdapter
from app.adapters.booking.native import NativeCalendarAdapter
from app.models import Business


async def get_booking_adapter(session: AsyncSession, business_id: UUID) -> BookingAdapter:
    business = await session.get(Business, business_id)
    if business is None:
        # Should never happen for an authenticated user, but fall back safely.
        return NativeCalendarAdapter(session, business_id)
    choice = (business.settings_json or {}).get("booking_adapter", "native")
    if choice == "native":
        return NativeCalendarAdapter(session, business_id)
    if choice == "google_calendar":
        raise NotImplementedError(
            "GoogleCalendarAdapter is not yet implemented. "
            "Set businesses.settings_json.booking_adapter to 'native' for now."
        )
    raise ValueError(f"Unknown booking adapter: {choice!r}")
