"""Booking adapter package.

Per-business adapter selection driven by `businesses.settings_json.booking_adapter`.
V1 ships `native`; `google_calendar` is a stub until that integration lands.
"""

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
from app.adapters.booking.factory import get_booking_adapter
from app.adapters.booking.native import NativeCalendarAdapter

__all__ = [
    "AvailabilityRequest",
    "BookingAdapter",
    "BookingPayload",
    "BookingResult",
    "CancelResult",
    "NativeCalendarAdapter",
    "OverlapError",
    "ReschedulePayload",
    "Slot",
    "get_booking_adapter",
]
