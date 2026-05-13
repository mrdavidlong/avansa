"""Booking adapter interface.

All calendar/scheduling back-ends implement BookingAdapter. V1 ships with
NativeCalendarAdapter (DB-only). V1.5 adds GoogleCalendarAdapter.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime


@dataclass
class Slot:
    """A single bookable time window."""

    provider_id: str
    provider_name: str
    start: datetime  # timezone-aware
    end: datetime    # timezone-aware
    service_id: str
    duration_min: int

    def label(self) -> str:
        """Human-readable label for the slot, e.g. 'Tuesday May 13, 10:00–11:30 AM'."""
        day = self.start.strftime("%A %B %-d")
        t_start = self.start.strftime("%-I:%M %p")
        t_end = self.end.strftime("%-I:%M %p")
        return f"{day}, {t_start}–{t_end}"


@dataclass
class AvailabilityRequest:
    business_id: str
    service_id: str
    date_range_start: date
    date_range_end: date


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
    sync_status: str  # "pending" | "synced"


class BookingAdapter(ABC):
    """Abstract booking back-end. Each method is async."""

    @abstractmethod
    async def get_availability(self, request: AvailabilityRequest) -> list[Slot]:
        """Return open slots within the requested date range."""

    @abstractmethod
    async def create_booking(self, payload: BookingPayload) -> BookingResult:
        """Persist a confirmed booking and return its ID."""
