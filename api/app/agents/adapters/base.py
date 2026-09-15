"""Booking adapter interface.

All calendar/scheduling back-ends implement BookingAdapter. V1 ships with
NativeCalendarAdapter (DB-only). V1.5 adds GoogleCalendarAdapter.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, time


@dataclass
class Slot:
    """A single bookable time window."""

    provider_id: str
    provider_name: str
    start: datetime  # UTC
    end: datetime    # UTC
    service_id: str
    duration_min: int
    tz: str = "UTC"  # business timezone name, e.g. "America/Los_Angeles"

    def label(self) -> str:
        """Human-readable label for the slot, e.g. 'Wednesday May 13, 10:00 AM to 11:30 AM'.
        Uses 'to' instead of an en-dash so TTS reads it naturally as a range."""
        import pytz
        local_tz = pytz.timezone(self.tz)
        local_start = self.start.astimezone(local_tz)
        local_end = self.end.astimezone(local_tz)
        day = local_start.strftime("%A %B %-d")
        t_start = local_start.strftime("%-I:%M %p")
        t_end = local_end.strftime("%-I:%M %p")
        return f"{day}, {t_start} to {t_end}"


@dataclass
class AvailabilityRequest:
    business_id: str
    service_id: str
    date_range_start: date
    date_range_end: date
    limit: int | None = None
    local_start_hour: int | None = None
    local_end_hour: int | None = None
    local_start_time: time | None = None
    after_start_time: datetime | None = None
    # Bookings to treat as if they didn't exist when computing overlaps.
    # Used during reschedule so the customer's own existing booking doesn't
    # block the slot they're trying to move into.
    exclude_booking_ids: tuple[str, ...] = ()
    # Restrict slots to one provider (UUID string) when the customer asked for a
    # specific person; None searches every provider at the business.
    provider_id: str | None = None


@dataclass
class BookingPayload:
    business_id: str
    lead_id: str | None
    customer_id: str | None
    service_id: str
    provider_id: str
    start: datetime
    end: datetime


@dataclass
class BookingResult:
    booking_id: str
    sync_status: str  # "pending" | "synced" | "error"


class BookingAdapter(ABC):
    """Abstract booking back-end. Each method is async."""

    @abstractmethod
    async def get_availability(self, request: AvailabilityRequest) -> list[Slot]:
        """Return open slots within the requested date range."""

    @abstractmethod
    async def create_booking(self, payload: BookingPayload) -> BookingResult:
        """Persist a confirmed booking and return its ID."""
