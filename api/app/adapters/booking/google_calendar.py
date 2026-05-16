"""GoogleCalendarAdapter: syncs bookings to Google Calendar.

Availability logic is delegated to the native DB approach (no GCal freebusy
in V1 — that's V1.5). What this adds over native: on create/reschedule/cancel,
a corresponding Google Calendar event is created/updated/deleted.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request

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
from app.adapters.booking.native import NativeCalendarAdapter
from app.core.config import settings
from app.models import Booking, Integration

log = logging.getLogger(__name__)

EXTERNAL_SYSTEM = "google_calendar"


def _build_service(integration: Integration):
    """Build an authenticated Google Calendar API service, refreshing token if needed."""
    creds = Credentials(
        token=integration.access_token,
        refresh_token=integration.refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
    )
    if integration.token_expiry and integration.token_expiry < datetime.now(timezone.utc):
        try:
            creds.refresh(Request())
            integration.access_token = creds.token
            if creds.expiry:
                integration.token_expiry = creds.expiry.replace(tzinfo=timezone.utc)
        except Exception:
            log.warning("Failed to refresh Google token for integration %s", integration.id)
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def _event_body(booking: Booking, service_name: str | None, customer_name: str | None) -> dict:
    summary = service_name or "Appointment"
    if customer_name:
        summary = f"{summary} – {customer_name}"
    return {
        "summary": summary,
        "start": {"dateTime": booking.start_time.isoformat(), "timeZone": "UTC"},
        "end": {"dateTime": booking.end_time.isoformat(), "timeZone": "UTC"},
        "description": f"Booking ID: {booking.id}\nManaged by Avansa",
    }


class GoogleCalendarAdapter(BookingAdapter):
    EXTERNAL_SYSTEM = "google_calendar"

    def __init__(self, session: AsyncSession, business_id: UUID, integration: Integration) -> None:
        self.session = session
        self.business_id = business_id
        self.integration = integration
        self._native = NativeCalendarAdapter(session, business_id)

    @property
    def _calendar_id(self) -> str:
        return self.integration.calendar_id or "primary"

    async def get_availability(self, request: AvailabilityRequest) -> list[Slot]:
        # V1: delegate to native DB-backed availability. V1.5: cross-check GCal freebusy.
        return await self._native.get_availability(request)

    async def create_booking(self, payload: BookingPayload) -> BookingResult:
        # Create in DB first (native handles overlap check and row insertion).
        native_result = await self._native.create_booking(payload)

        booking = await self.session.get(Booking, native_result.booking_id)
        if booking is None:
            return native_result  # shouldn't happen

        # Stamp as google_calendar immediately so it shows up correctly even if GCal fails.
        booking.external_system = EXTERNAL_SYSTEM
        booking.sync_status = "pending"

        try:
            service = _build_service(self.integration)
            body = _event_body(
                booking,
                service_name=booking.service_name,
                customer_name=booking.customer_name,
            )
            event = service.events().insert(calendarId=self._calendar_id, body=body).execute()
            booking.external_booking_id = event["id"]
            booking.sync_status = "synced"
        except HttpError as exc:
            log.error("Google Calendar create failed for booking %s: %s", booking.id, exc)
            booking.sync_status = "error"
        except Exception as exc:
            log.error("Unexpected error syncing booking %s to GCal: %s", booking.id, exc)
            booking.sync_status = "error"

        await self.session.flush()
        return BookingResult(
            booking_id=booking.id,
            external_system=EXTERNAL_SYSTEM,
            external_booking_id=booking.external_booking_id,
            sync_status=booking.sync_status,
        )

    async def reschedule_booking(self, booking_id: UUID, payload: ReschedulePayload) -> BookingResult:
        result = await self._native.reschedule_booking(booking_id, payload)

        booking = await self.session.get(Booking, booking_id)
        if booking is None or not booking.external_booking_id:
            return result

        try:
            service = _build_service(self.integration)
            patch = {
                "start": {"dateTime": payload.start_time.isoformat(), "timeZone": "UTC"},
                "end": {"dateTime": payload.end_time.isoformat(), "timeZone": "UTC"},
            }
            service.events().patch(
                calendarId=self._calendar_id,
                eventId=booking.external_booking_id,
                body=patch,
            ).execute()
            booking.sync_status = "synced"
        except HttpError as exc:
            log.error("Google Calendar patch failed for booking %s: %s", booking_id, exc)
            booking.sync_status = "error"

        await self.session.flush()
        return BookingResult(
            booking_id=booking_id,
            external_system=EXTERNAL_SYSTEM,
            external_booking_id=booking.external_booking_id,
            sync_status=booking.sync_status,
        )

    async def cancel_booking(self, booking_id: UUID, reason: str | None = None) -> CancelResult:
        booking = await self.session.get(Booking, booking_id)
        external_booking_id = booking.external_booking_id if booking else None

        result = await self._native.cancel_booking(booking_id, reason)

        if external_booking_id:
            try:
                service = _build_service(self.integration)
                service.events().delete(
                    calendarId=self._calendar_id,
                    eventId=external_booking_id,
                ).execute()
            except HttpError as exc:
                # 410 = already deleted in GCal — that's fine
                if exc.resp.status != 410:
                    log.error("Google Calendar delete failed for booking %s: %s", booking_id, exc)

        return result
