"""NativeCalendarAdapter: availability + bookings backed by our own tables.

Defaults for service businesses that don't use an external calendar today.
External-system field on Booking is stamped `"native"` so the dashboard knows
the source.
"""

from __future__ import annotations

import zoneinfo
from datetime import datetime, time, timedelta, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.booking.base import (
    AvailabilityRequest,
    BookingAdapter,
    BookingPayload,
    BookingResult,
    CancelResult,
    OverlapError,
    ReschedulePayload,
    Slot,
)
from app.models import (
    Booking,
    Business,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    business_appointment_gap_min,
    provider_can_perform,
)

# Gap (minutes) between consecutive bookings for the same provider is
# per-business: stored at settings_json.appointment_gap_min and read via
# business_appointment_gap_min() (default 0). Spec: ARCHITECTURE §5.

# Candidate slot starts are spaced this often within a provider's daily window.
# 30 min is dense enough for 60- and 90-minute services without blowing up the
# response.
SLOT_INCREMENT_MIN = 30


def _ensure_aware(dt: datetime) -> datetime:
    """SQLite via aiosqlite may strip tzinfo. Treat naive datetimes as UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class NativeCalendarAdapter(BookingAdapter):
    EXTERNAL_SYSTEM = "native"

    def __init__(self, session: AsyncSession, business_id: UUID) -> None:
        self.session = session
        self.business_id = business_id

    # ── Availability ────────────────────────────────────────────────────

    async def get_availability(self, request: AvailabilityRequest) -> list[Slot]:
        if request.business_id != self.business_id:
            return []

        business = await self.session.get(Business, self.business_id)
        if business is None:
            return []
        tz = zoneinfo.ZoneInfo(business.timezone)

        service = await self.session.get(ServiceCatalogItem, request.service_id)
        if service is None or service.business_id != self.business_id:
            return []
        duration = timedelta(minutes=service.duration_min)

        prov_stmt = select(Provider).where(Provider.business_id == self.business_id)
        if request.provider_id is not None:
            prov_stmt = prov_stmt.where(Provider.id == request.provider_id)
        providers = [
            provider
            for provider in (await self.session.execute(prov_stmt)).scalars().all()
            if provider_can_perform(provider, service)
        ]
        if not providers:
            return []
        provider_ids = [p.id for p in providers]

        avail_rows = list(
            (
                await self.session.execute(
                    select(ProviderAvailability).where(
                        ProviderAvailability.provider_id.in_(provider_ids)
                    )
                )
            )
            .scalars()
            .all()
        )
        avail_index: dict[UUID, dict[int, list[tuple[time, time]]]] = {}
        for r in avail_rows:
            avail_index.setdefault(r.provider_id, {}).setdefault(r.weekday, []).append(
                (r.start_time, r.end_time)
            )

        gap = timedelta(minutes=business_appointment_gap_min(business))
        date_from = _ensure_aware(request.date_from)
        date_to = _ensure_aware(request.date_to)
        now_utc = datetime.now(timezone.utc)

        bookings = list(
            (
                await self.session.execute(
                    select(Booking)
                    .where(Booking.business_id == self.business_id)
                    .where(Booking.provider_id.in_(provider_ids))
                    .where(Booking.status != "cancelled")
                    .where(Booking.start_time < date_to + gap)
                    .where(Booking.end_time > date_from - gap)
                )
            )
            .scalars()
            .all()
        )
        # Inflate each existing booking by the appointment gap on BOTH sides
        # — keeps the overlap test below symmetric regardless of which side
        # a candidate slot falls on.
        busy: dict[UUID, list[tuple[datetime, datetime]]] = {}
        for b in bookings:
            if b.provider_id is None:
                continue
            b_start = _ensure_aware(b.start_time)
            b_end = _ensure_aware(b.end_time)
            busy.setdefault(b.provider_id, []).append((b_start - gap, b_end + gap))

        increment = timedelta(minutes=SLOT_INCREMENT_MIN)
        slots: list[Slot] = []

        cur_date = date_from.astimezone(tz).date()
        last_date = date_to.astimezone(tz).date()
        while cur_date <= last_date:
            weekday = cur_date.weekday()
            for prov in providers:
                for win_start, win_end in avail_index.get(prov.id, {}).get(weekday, []):
                    window_start = datetime.combine(cur_date, win_start, tzinfo=tz)
                    window_end = datetime.combine(cur_date, win_end, tzinfo=tz)
                    candidate = window_start
                    while candidate + duration <= window_end:
                        slot_end = candidate + duration
                        candidate_utc = candidate.astimezone(timezone.utc)
                        if slot_end <= date_from or candidate >= date_to:
                            candidate += increment
                            continue
                        if candidate_utc <= now_utc:
                            candidate += increment
                            continue
                        if any(
                            b_start < slot_end and b_end > candidate
                            for b_start, b_end in busy.get(prov.id, [])
                        ):
                            candidate += increment
                            continue
                        slots.append(
                            Slot(
                                start_time=candidate_utc,
                                end_time=slot_end.astimezone(timezone.utc),
                                provider_id=prov.id,
                                provider_name=prov.name,
                            )
                        )
                        candidate += increment
            cur_date += timedelta(days=1)

        slots.sort(key=lambda s: (s.start_time, str(s.provider_id)))
        return slots

    # ── Booking mutations ───────────────────────────────────────────────

    async def create_booking(self, payload: BookingPayload) -> BookingResult:
        if payload.business_id != self.business_id:
            raise PermissionError("business_id mismatch")
        if payload.provider_id is not None:
            await self._raise_if_overlap(
                payload.provider_id, payload.start_time, payload.end_time
            )

        booking = Booking(
            business_id=payload.business_id,
            service_id=payload.service_id,
            provider_id=payload.provider_id,
            customer_id=payload.customer_id,
            lead_id=payload.lead_id,
            start_time=payload.start_time,
            end_time=payload.end_time,
            status="scheduled",
            external_system=self.EXTERNAL_SYSTEM,
            sync_status="synced",
        )
        self.session.add(booking)
        try:
            await self.session.flush()
        except IntegrityError as e:
            await self.session.rollback()
            raise OverlapError(
                f"Booking overlaps an existing one for provider {payload.provider_id}"
            ) from e

        return BookingResult(
            booking_id=booking.id,
            external_system=self.EXTERNAL_SYSTEM,
            sync_status="synced",
        )

    async def reschedule_booking(
        self, booking_id: UUID, payload: ReschedulePayload
    ) -> BookingResult:
        booking = await self.session.get(Booking, booking_id)
        if booking is None or booking.business_id != self.business_id:
            raise LookupError(f"Booking {booking_id} not found")

        # A reschedule may also hand the booking to another provider (see
        # ReschedulePayload.provider_id); check overlap against whoever gets it.
        target_provider_id = payload.provider_id or booking.provider_id
        if target_provider_id is not None:
            await self._raise_if_overlap(
                target_provider_id,
                payload.start_time,
                payload.end_time,
                exclude_booking_id=booking.id,
            )

        booking.start_time = payload.start_time
        booking.end_time = payload.end_time
        booking.provider_id = target_provider_id
        try:
            await self.session.flush()
        except IntegrityError as e:
            await self.session.rollback()
            raise OverlapError(
                f"Rescheduled slot overlaps an existing booking for provider {booking.provider_id}"
            ) from e

        return BookingResult(
            booking_id=booking.id,
            external_system=self.EXTERNAL_SYSTEM,
            sync_status="synced",
        )

    async def cancel_booking(self, booking_id: UUID, reason: str | None = None) -> CancelResult:
        booking = await self.session.get(Booking, booking_id)
        if booking is None or booking.business_id != self.business_id:
            raise LookupError(f"Booking {booking_id} not found")
        booking.status = "cancelled"
        await self.session.flush()
        return CancelResult(booking_id=booking.id, reason=reason)

    # ── Internal ────────────────────────────────────────────────────────

    async def _raise_if_overlap(
        self,
        provider_id: UUID,
        start: datetime,
        end: datetime,
        exclude_booking_id: UUID | None = None,
    ) -> None:
        business = await self.session.get(Business, self.business_id)
        gap = timedelta(minutes=business_appointment_gap_min(business))
        start = _ensure_aware(start)
        end = _ensure_aware(end)
        stmt = (
            select(Booking)
            .where(Booking.business_id == self.business_id)
            .where(Booking.provider_id == provider_id)
            .where(Booking.status != "cancelled")
            .where(Booking.start_time < end + gap)
            .where(Booking.end_time > start - gap)
        )
        if exclude_booking_id is not None:
            stmt = stmt.where(Booking.id != exclude_booking_id)
        conflict = (await self.session.execute(stmt)).scalars().first()
        if conflict is not None:
            raise OverlapError(
                f"Provider {provider_id} already booked from "
                f"{conflict.start_time} to {conflict.end_time} (booking {conflict.id})"
            )
