"""Native calendar adapter — availability from provider_availability + bookings tables.

No external calendar integration. V1 default for all businesses.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking, Business, Provider, ProviderAvailability, ServiceCatalogItem

from .base import AvailabilityRequest, BookingAdapter, BookingPayload, BookingResult, Slot


class NativeCalendarAdapter(BookingAdapter):
    """Computes availability purely from DB rows."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_availability(self, request: AvailabilityRequest) -> list[Slot]:
        """Return open slots for the requested service and date range.

        Algorithm (deterministic, no optimization):
        - For each day in the range, find providers with availability on that weekday.
        - Generate candidate start times every 30 minutes within their window.
        - Exclude any slot that overlaps an existing booking for that provider.
        - Cap results at 6 slots so the agent's reply stays concise.
        """
        db = self._db

        # Load the service to get duration.
        from uuid import UUID as _UUID
        service = await db.get(ServiceCatalogItem, _UUID(request.service_id))
        if service is None:
            return []
        duration = timedelta(minutes=service.duration_min)

        # Load business timezone.
        business = await db.get(Business, _UUID(request.business_id))
        tz = pytz.timezone(business.timezone if business else "America/Los_Angeles")

        # Load providers for this business.
        providers_result = await db.execute(
            select(Provider).where(Provider.business_id == _UUID(request.business_id))
        )
        providers = providers_result.scalars().all()
        if not providers:
            return []

        # Load all availability rows for these providers in one query.
        provider_ids = [p.id for p in providers]
        avail_result = await db.execute(
            select(ProviderAvailability).where(ProviderAvailability.provider_id.in_(provider_ids))
        )
        availability_rows = avail_result.scalars().all()
        # Group by (provider_id, weekday)
        avail_map: dict[tuple, list[ProviderAvailability]] = {}
        for row in availability_rows:
            key = (row.provider_id, row.weekday)
            avail_map.setdefault(key, []).append(row)

        # Load existing bookings in the date range (to subtract).
        range_start = datetime.combine(request.date_range_start, datetime.min.time()).replace(tzinfo=timezone.utc)
        range_end = datetime.combine(request.date_range_end, datetime.max.time()).replace(tzinfo=timezone.utc)
        bookings_result = await db.execute(
            select(Booking).where(
                Booking.provider_id.in_(provider_ids),
                Booking.start_time >= range_start,
                Booking.start_time <= range_end,
                Booking.status.in_(["scheduled", "rescheduled"]),
            )
        )
        existing_bookings = bookings_result.scalars().all()
        # Group by provider_id for fast lookup.
        # Treat naive datetimes as UTC (SQLite test DB doesn't persist tzinfo).
        def _utc(dt: datetime) -> datetime:
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

        booked_windows: dict[str, list[tuple[datetime, datetime]]] = {}
        for b in existing_bookings:
            pid = str(b.provider_id)
            booked_windows.setdefault(pid, []).append((_utc(b.start_time), _utc(b.end_time)))

        slots: list[Slot] = []
        provider_map = {p.id: p for p in providers}

        current_day = request.date_range_start
        while current_day <= request.date_range_end and len(slots) < 6:
            weekday = current_day.weekday()  # 0=Mon, 6=Sun

            for provider in providers:
                windows = avail_map.get((provider.id, weekday), [])
                for window in windows:
                    # Generate candidate slot start times every 30 min.
                    slot_start_local = datetime.combine(current_day, window.start_time)
                    window_end_local = datetime.combine(current_day, window.end_time)

                    while slot_start_local + duration <= window_end_local:
                        slot_end_local = slot_start_local + duration

                        # Convert to UTC for overlap check.
                        slot_start_utc = tz.localize(slot_start_local).astimezone(timezone.utc)
                        slot_end_utc = tz.localize(slot_end_local).astimezone(timezone.utc)

                        # Check overlap with existing bookings.
                        pid_str = str(provider.id)
                        overlap = any(
                            b_start < slot_end_utc and b_end > slot_start_utc
                            for b_start, b_end in booked_windows.get(pid_str, [])
                        )

                        if not overlap:
                            slots.append(
                                Slot(
                                    provider_id=str(provider.id),
                                    provider_name=provider.name,
                                    start=slot_start_utc,
                                    end=slot_end_utc,
                                    service_id=request.service_id,
                                    duration_min=service.duration_min,
                                    tz=tz.zone,
                                )
                            )
                            if len(slots) >= 6:
                                break

                        slot_start_local += timedelta(minutes=30)

                    if len(slots) >= 6:
                        break
                if len(slots) >= 6:
                    break

            current_day += timedelta(days=1)

        return slots

    async def create_booking(self, payload: BookingPayload) -> BookingResult:
        """Insert a Booking row and return its ID."""
        from uuid import UUID as _UUID

        booking = Booking(
            business_id=_UUID(payload.business_id),
            lead_id=_UUID(payload.lead_id) if payload.lead_id else None,
            customer_id=_UUID(payload.customer_id) if payload.customer_id else None,
            service_id=_UUID(payload.service_id),
            provider_id=_UUID(payload.provider_id),
            start_time=payload.start,
            end_time=payload.end,
            status="scheduled",
            sync_status="pending",
        )
        self._db.add(booking)
        await self._db.flush()
        await self._db.refresh(booking)
        return BookingResult(booking_id=str(booking.id), sync_status="pending")
