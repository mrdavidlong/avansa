"""BookingAdapter ABC — see ARCHITECTURE_v3 §4.

Methods are async to match the rest of the codebase. Payload types are simple
dataclasses; Pydantic is reserved for HTTP boundary schemas.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID


# ── Dataclass payload types ────────────────────────────────────────────────


@dataclass(frozen=True)
class AvailabilityRequest:
    business_id: UUID
    service_id: UUID
    date_from: datetime
    date_to: datetime
    provider_id: UUID | None = None  # optional filter


@dataclass(frozen=True)
class Slot:
    start_time: datetime
    end_time: datetime
    provider_id: UUID
    provider_name: str


@dataclass(frozen=True)
class BookingPayload:
    business_id: UUID
    service_id: UUID
    provider_id: UUID | None
    customer_id: UUID | None
    lead_id: UUID | None
    start_time: datetime
    end_time: datetime


@dataclass(frozen=True)
class BookingResult:
    booking_id: UUID
    external_booking_id: str | None = None
    external_system: str | None = None
    sync_status: str = "pending"
    extras: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ReschedulePayload:
    start_time: datetime
    end_time: datetime
    reason: str | None = None
    # Move the booking to this provider as well; None keeps the current one.
    # Set when the new slot is only open with a different team member.
    provider_id: UUID | None = None


@dataclass(frozen=True)
class CancelResult:
    booking_id: UUID
    reason: str | None = None


# ── Errors ────────────────────────────────────────────────────────────────


class BookingAdapterError(Exception):
    """Base class for adapter-raised errors."""


class OverlapError(BookingAdapterError):
    """Raised when a booking would overlap an existing one for the same provider."""


# ── ABC ───────────────────────────────────────────────────────────────────


class BookingAdapter(ABC):
    """Abstract booking adapter.

    Implementations: NativeCalendarAdapter (V1, default),
    GoogleCalendarAdapter (V1, opt-in — not yet built),
    HousecallProAdapter (V1.5), BoulevardAdapter / MindbodyAdapter (V2).
    """

    @abstractmethod
    async def get_availability(self, request: AvailabilityRequest) -> list[Slot]:
        """Return bookable slots in the requested range."""

    @abstractmethod
    async def create_booking(self, payload: BookingPayload) -> BookingResult:
        """Create a booking. Must raise OverlapError on same-provider conflict."""

    @abstractmethod
    async def reschedule_booking(
        self, booking_id: UUID, payload: ReschedulePayload
    ) -> BookingResult:
        """Move a booking to a new slot. Must raise OverlapError on conflict."""

    @abstractmethod
    async def cancel_booking(self, booking_id: UUID, reason: str | None = None) -> CancelResult:
        """Cancel a booking by id."""
