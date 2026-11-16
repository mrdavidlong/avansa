"""Native calendar adapter — availability from provider_availability + bookings tables.

When the business has Google Calendar connected, time blocked on that
calendar is subtracted too (app.adapters.booking.google_calendar.google_busy_windows).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytz
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.booking.google_calendar import google_busy_windows
from app.models import (
    Booking,
    Business,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    business_appointment_gap_min,
    provider_can_perform,
)

from .base import AvailabilityRequest, BookingAdapter, BookingPayload, BookingResult, Slot

log = structlog.get_logger()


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
        - Stop once request.limit bookable slots have been found, when provided.
        """
        db = self._db

        # Load the service to get duration.
        from uuid import UUID as _UUID

        service = await db.get(ServiceCatalogItem, _UUID(request.service_id))
        if service is None:
            log.warning("availability.service_not_found", service_id=request.service_id)
            return []
        duration = timedelta(minutes=service.duration_min)

        # Load business timezone.
        business = await db.get(Business, _UUID(request.business_id))
        tz = pytz.timezone(business.timezone if business else "America/Los_Angeles")

        log.info(
            "availability.request",
            business_id=request.business_id,
            service=service.name,
            duration_min=service.duration_min,
            date_range_start=str(request.date_range_start),
            date_range_end=str(request.date_range_end),
            business_tz=tz.zone,
            limit=request.limit,
            local_start_hour=request.local_start_hour,
            local_end_hour=request.local_end_hour,
            after_start_time=request.after_start_time.isoformat()
            if request.after_start_time
            else None,
        )

        # Load providers for this business.
        provider_query = select(Provider).where(Provider.business_id == _UUID(request.business_id))
        if request.provider_id is not None:
            provider_query = provider_query.where(Provider.id == _UUID(request.provider_id))
        providers_result = await db.execute(provider_query)
        all_providers = providers_result.scalars().all()
        # Only providers with every skill the service requires can be offered.
        # create_booking re-checks the chosen slot against this same method, so
        # the rule also guards the booking itself.
        providers = [p for p in all_providers if provider_can_perform(p, service)]
        if not providers:
            log.warning(
                "availability.no_providers",
                business_id=request.business_id,
                service=service.name,
                providers_without_required_skills=[p.name for p in all_providers],
            )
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

        log.info(
            "availability.providers_loaded",
            providers=[p.name for p in providers],
            availability_rules=len(availability_rows),
        )

        # Load existing bookings in the date range (to subtract).
        range_start = tz.localize(
            datetime.combine(request.date_range_start, datetime.min.time())
        ).astimezone(timezone.utc)
        range_end = tz.localize(
            datetime.combine(request.date_range_end, datetime.max.time())
        ).astimezone(timezone.utc)
        bookings_result = await db.execute(
            select(Booking)
            .where(
                Booking.provider_id.in_(provider_ids),
                Booking.start_time >= range_start,
                Booking.start_time <= range_end,
                Booking.status.in_(["scheduled", "rescheduled"]),
            )
            .order_by(Booking.start_time.asc())
        )
        existing_bookings = bookings_result.scalars().all()
        # During reschedule, the customer's own booking is going to vacate the
        # slot — don't let it block the new time they're trying to pick. But
        # we still want to hide its EXACT current slot from the offer list
        # (no point offering the time the customer is moving away from).
        current_slot_keys: set[tuple[str, datetime]] = set()
        if request.exclude_booking_ids:
            excluded = set(request.exclude_booking_ids)
            current_bookings = [b for b in existing_bookings if str(b.id) in excluded]
            existing_bookings = [b for b in existing_bookings if str(b.id) not in excluded]
            for b in current_bookings:
                start_utc = (
                    b.start_time
                    if b.start_time.tzinfo
                    else b.start_time.replace(tzinfo=timezone.utc)
                )
                current_slot_keys.add((str(b.provider_id), start_utc))
        # Group by provider_id for fast lookup.
        # Treat naive datetimes as UTC (SQLite test DB doesn't persist tzinfo).
        # Inflate each booking with the same appointment gap enforced at booking
        # creation time so we never offer a slot that create_booking rejects.
        appointment_gap = timedelta(minutes=business_appointment_gap_min(business))

        def _utc(dt: datetime) -> datetime:
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

        booked_windows: dict[str, list[tuple[datetime, datetime]]] = {}
        for b in existing_bookings:
            pid = str(b.provider_id)
            booked_windows.setdefault(pid, []).append(
                (_utc(b.start_time) - appointment_gap, _utc(b.end_time) + appointment_gap)
            )

        # Time the owner blocked straight on their connected Google Calendar
        # (a day off, a supplier visit). It's the business's calendar, so it
        # blocks every provider. Empty when Google isn't connected or can't be
        # read; see google_busy_windows.
        calendar_busy: list[tuple[datetime, datetime]] = []
        if business is not None:
            calendar_busy = await google_busy_windows(db, business.id, range_start, range_end, tz)
            if calendar_busy:
                log.info("availability.google_busy", count=len(calendar_busy))

        if existing_bookings:
            log.info(
                "availability.existing_bookings",
                count=len(existing_bookings),
                bookings=[
                    {
                        "id": str(b.id),
                        "provider_id": str(b.provider_id),
                        "start_utc": _utc(b.start_time).isoformat(),
                        "end_utc": _utc(b.end_time).isoformat(),
                        "start_local": _utc(b.start_time)
                        .astimezone(tz)
                        .strftime("%a %b %-d %-I:%M %p %Z"),
                        "end_local": _utc(b.end_time)
                        .astimezone(tz)
                        .strftime("%a %b %-d %-I:%M %p %Z"),
                        "status": b.status,
                    }
                    for b in existing_bookings
                ],
            )
        else:
            log.info("availability.existing_bookings", count=0)

        slots: list[Slot] = []
        skipped_overlap: int = 0
        skipped_past: int = 0
        now_utc = datetime.now(timezone.utc)
        # A slot starting within the gap/travel-time window from right now isn't
        # realistically bookable — this is the same appointment_gap already padded
        # between existing bookings (BACKLOG.md #9), just anchored to "now" instead
        # of a neighboring booking. Businesses with no gap configured (default 0,
        # e.g. in-office verticals that book back-to-back) see no change.
        earliest_bookable_utc = now_utc + appointment_gap
        limit = request.limit if request.limit and request.limit > 0 else None
        after_start_utc = None
        if request.after_start_time is not None:
            after_start_utc = (
                request.after_start_time
                if request.after_start_time.tzinfo
                else request.after_start_time.replace(tzinfo=timezone.utc)
            ).astimezone(timezone.utc)

        current_day = request.date_range_start
        while current_day <= request.date_range_end and (limit is None or len(slots) < limit):
            weekday = current_day.weekday()  # 0=Mon, 6=Sun

            for provider in providers:
                windows = avail_map.get((provider.id, weekday), [])
                if not windows:
                    log.debug(
                        "availability.no_window",
                        date=str(current_day),
                        weekday=current_day.strftime("%A"),
                        provider=provider.name,
                    )
                for window in windows:
                    # Generate candidate slot start times every 30 min.
                    slot_start_local = datetime.combine(current_day, window.start_time)
                    window_end_local = datetime.combine(current_day, window.end_time)

                    while slot_start_local + duration <= window_end_local:
                        slot_end_local = slot_start_local + duration

                        # Convert to UTC for overlap check.
                        slot_start_utc = tz.localize(slot_start_local).astimezone(timezone.utc)
                        slot_end_utc = tz.localize(slot_end_local).astimezone(timezone.utc)

                        if slot_start_utc <= earliest_bookable_utc:
                            skipped_past += 1
                            log.debug(
                                "availability.slot_past",
                                provider=provider.name,
                                start_utc=slot_start_utc.isoformat(),
                                start_local=slot_start_local.strftime("%a %b %-d %-I:%M %p"),
                                now_utc=now_utc.isoformat(),
                                now_local=now_utc.astimezone(tz).strftime("%a %b %-d %-I:%M %p %Z"),
                                earliest_bookable_utc=earliest_bookable_utc.isoformat(),
                            )
                            slot_start_local += timedelta(minutes=30)
                            continue

                        if after_start_utc is not None and slot_start_utc <= after_start_utc:
                            slot_start_local += timedelta(minutes=30)
                            continue

                        if (
                            request.local_start_hour is not None
                            and slot_start_local.hour < request.local_start_hour
                        ):
                            slot_start_local += timedelta(minutes=30)
                            continue

                        if (
                            request.local_end_hour is not None
                            and slot_start_local.hour >= request.local_end_hour
                        ):
                            slot_start_local += timedelta(minutes=30)
                            continue

                        if (
                            request.local_start_time is not None
                            and slot_start_local.time() != request.local_start_time
                        ):
                            slot_start_local += timedelta(minutes=30)
                            continue

                        pid_str = str(provider.id)
                        # Hide the customer's exact current slot during reschedule —
                        # they wouldn't pick the time they're trying to leave.
                        if (pid_str, slot_start_utc) in current_slot_keys:
                            slot_start_local += timedelta(minutes=30)
                            continue

                        # Check overlap with existing bookings.
                        overlap = any(
                            b_start < slot_end_utc and b_end > slot_start_utc
                            for b_start, b_end in booked_windows.get(pid_str, [])
                        ) or any(
                            busy_start < slot_end_utc and busy_end > slot_start_utc
                            for busy_start, busy_end in calendar_busy
                        )

                        if overlap:
                            skipped_overlap += 1
                            log.debug(
                                "availability.slot_blocked",
                                provider=provider.name,
                                start_utc=slot_start_utc.isoformat(),
                                start_local=slot_start_local.strftime("%a %b %-d %-I:%M %p"),
                            )
                        else:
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
                            if limit is not None and len(slots) >= limit:
                                break

                        slot_start_local += timedelta(minutes=30)

                    if limit is not None and len(slots) >= limit:
                        break
                if limit is not None and len(slots) >= limit:
                    break

            current_day += timedelta(days=1)

        log.info(
            "availability.result",
            slots_found=len(slots),
            slots_skipped_overlap=skipped_overlap,
            slots_skipped_past=skipped_past,
            limit=limit,
            first_slot=slots[0].label() if slots else None,
            last_slot=slots[-1].label() if slots else None,
        )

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
            external_system="native",
            sync_status="synced",
        )
        self._db.add(booking)
        await self._db.flush()
        await self._db.refresh(booking)
        return BookingResult(booking_id=str(booking.id), sync_status="synced")
