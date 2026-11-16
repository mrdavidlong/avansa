"""GoogleCalendarAdapter: syncs bookings to Google Calendar.

Availability is computed by the native DB walk (app/agents/adapters/native.py),
which also subtracts the busy times on the business's Google Calendar
(`google_busy_windows` below) so the AI never books over a block or time off
the owner put straight on the calendar. What the adapter adds over native: on
create/reschedule/cancel, a corresponding Google Calendar event is
created/updated/deleted.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any
from uuid import UUID

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request

import pytz
from sqlalchemy import select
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
from app.models import (
    Booking,
    Business,
    Customer,
    Integration,
    Lead,
    Provider,
    ServiceCatalogItem,
    business_video_meeting_enabled,
)

log = logging.getLogger(__name__)

EXTERNAL_SYSTEM = "google_calendar"

# Surfaced on the booking detail page when the GCal refresh token dies. Kept
# concise and actionable — the owner needs to know what to do next, not what
# OAuth error code Google returned.
TOKEN_REVOKED_REASON = (
    "Google Calendar disconnected — reconnect to sync this booking to your calendar."
)


def _build_service(integration: Integration):
    """Build an authenticated Google Calendar API service, refreshing token if needed.

    A refresh failure (revoked / expired refresh token) is *not* swallowed: it
    propagates as ``RefreshError`` so callers can mark the integration dead
    instead of silently producing 401s on every subsequent API call.
    """
    creds = Credentials(
        token=integration.access_token,
        refresh_token=integration.refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
    )
    if integration.token_expiry and integration.token_expiry < datetime.now(timezone.utc):
        creds.refresh(Request())
        integration.access_token = creds.token
        if creds.expiry:
            integration.token_expiry = creds.expiry.replace(tzinfo=timezone.utc)
    return build("calendar", "v3", credentials=creds, cache_discovery=False)



# Most events one availability lookup reads from Google. A lookup spans at
# most about a week, so this is far more than any real calendar holds; past
# it the rest are ignored (and logged) rather than paging forever.
MAX_BUSY_EVENTS = 500


def _list_calendar_events(
    integration: Integration, start_utc: datetime, end_utc: datetime
) -> list[dict[str, Any]]:
    """Every event on the connected calendar overlapping [start_utc, end_utc).

    Recurring events come back as their individual occurrences
    (singleEvents). Blocking Google API call: run it off the event loop.
    Raises whatever the Google client raises (RefreshError, HttpError).
    """
    service = _build_service(integration)
    events: list[dict[str, Any]] = []
    page_token: str | None = None
    while len(events) < MAX_BUSY_EVENTS:
        response = (
            service.events()
            .list(
                calendarId=integration.calendar_id or "primary",
                timeMin=start_utc.isoformat(),
                timeMax=end_utc.isoformat(),
                singleEvents=True,
                maxResults=250,
                pageToken=page_token,
            )
            .execute()
        )
        events.extend(response.get("items", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            return events
    log.warning(
        "Google busy lookup for business %s stopped at %d events", integration.business_id, len(events)
    )
    return events[:MAX_BUSY_EVENTS]


def _event_window(event: dict[str, Any], tz: pytz.BaseTzInfo) -> tuple[datetime, datetime] | None:
    """An event's (start, end) in UTC, or None when it has no usable times.

    Timed events carry `dateTime`; all-day events carry `date` and cover
    whole days in the business's timezone (`end.date` is exclusive).
    """
    start, end = event.get("start", {}), event.get("end", {})
    if start.get("dateTime") and end.get("dateTime"):
        return (
            datetime.fromisoformat(start["dateTime"]).astimezone(timezone.utc),
            datetime.fromisoformat(end["dateTime"]).astimezone(timezone.utc),
        )
    if start.get("date") and end.get("date"):
        first_day, day_after_last = date.fromisoformat(start["date"]), date.fromisoformat(end["date"])
        return (
            tz.localize(datetime.combine(first_day, time.min)).astimezone(timezone.utc),
            tz.localize(datetime.combine(day_after_last, time.min)).astimezone(timezone.utc),
        )
    return None


def _blocks_time(event: dict[str, Any], avansa_event_ids: set[str]) -> bool:
    """Whether an event on the business's calendar makes that time busy.

    Skipped: Avansa's own booking events (their booking already blocks its
    technician, and counting the event too would block every technician at
    that time), cancelled events, events marked "free" (transparent; Google's
    default for all-day events), and invitations the calendar's owner declined.
    """
    if event.get("id") in avansa_event_ids:
        return False
    if event.get("status") == "cancelled" or event.get("transparency") == "transparent":
        return False
    return not any(
        attendee.get("self") and attendee.get("responseStatus") == "declined"
        for attendee in event.get("attendees", [])
    )


async def _avansa_event_ids(session: AsyncSession, business_id: UUID) -> set[str]:
    """Google event ids of the business's own Avansa bookings.

    Every synced booking has a matching event on the connected calendar;
    callers skip those so a booking isn't counted (or shown) twice.
    """
    return set(
        (
            await session.scalars(
                select(Booking.external_booking_id).where(
                    Booking.business_id == business_id,
                    Booking.external_system == EXTERNAL_SYSTEM,
                    Booking.external_booking_id.is_not(None),
                )
            )
        ).all()
    )


async def google_busy_windows(
    session: AsyncSession,
    business_id: UUID,
    start_utc: datetime,
    end_utc: datetime,
    tz: pytz.BaseTzInfo,
) -> list[tuple[datetime, datetime]]:
    """Busy times on the business's connected Google Calendar, as UTC (start, end) pairs.

    Why: owners block time (a day off, a supplier visit) straight on their
    Google Calendar. Availability used to read only Avansa's own bookings, so
    the AI could book a customer into that block (BACKLOG #12). The calendar
    is the business's, not a technician's, so a block there blocks everyone
    (the conservative reading, PRD §11).

    Args:
        session: Open session (reads the integration and Avansa's own event ids).
        business_id: The business whose calendar to read.
        start_utc, end_utc: The window being searched for slots (aware UTC).
        tz: The business's timezone, for all-day events.

    Returns:
        The busy windows; empty when Google Calendar isn't connected. If
        Google can't be read (revoked access, outage), logs
        "Google busy lookup failed" at error level and returns empty, so
        availability falls back to Avansa's own bookings, as before this
        check existed, rather than offering nothing.
    """
    integration = await session.scalar(
        select(Integration).where(
            Integration.business_id == business_id, Integration.provider == EXTERNAL_SYSTEM
        )
    )
    if integration is None:
        return []
    avansa_event_ids = await _avansa_event_ids(session, business_id)
    try:
        events = await asyncio.to_thread(_list_calendar_events, integration, start_utc, end_utc)
    except Exception as exc:
        log.error("Google busy lookup failed for business %s: %s", business_id, exc)
        return []
    windows = []
    for event in events:
        if not _blocks_time(event, avansa_event_ids):
            continue
        window = _event_window(event, tz)
        if window is not None:
            windows.append(window)
    return windows

@dataclass(frozen=True)
class GoogleCalendarItem:
    """One event from the owner's Google Calendar, shaped for the dashboard calendar view.

    Read-only by design: the dashboard shows these for context ("why is
    Tuesday blocked?") and links out to Google to change them.
    """

    id: str  # Google's event id (per occurrence for recurring events)
    title: str  # the event's summary, or "Busy" when Google hides it (private events)
    start: datetime  # aware UTC
    end: datetime  # aware UTC; exclusive
    all_day: bool  # Google "date" event rather than a timed "dateTime" one
    busy: bool  # whether it blocks AI availability (see `_blocks_time`)
    html_link: str | None  # opens the event in Google Calendar


class GoogleCalendarReadError(Exception):
    """The connected Google Calendar couldn't be read.

    `needs_reconnect` is True when Google refused our credentials (revoked or
    expired access), so the owner must reconnect in Settings; False for
    anything else (outage, rate limit), where trying again later may work.
    """

    def __init__(self, message: str, *, needs_reconnect: bool) -> None:
        super().__init__(message)
        self.needs_reconnect = needs_reconnect


async def list_google_calendar_items(
    session: AsyncSession,
    business_id: UUID,
    start_utc: datetime,
    end_utc: datetime,
    tz: pytz.BaseTzInfo,
) -> list[GoogleCalendarItem] | None:
    """The owner's own Google Calendar events in a window, for the dashboard calendar view.

    Why: owners keep personal blocks, supplier visits and time off on the
    calendar they connected. Showing those beside Avansa's bookings explains
    the AI's availability without the owner switching apps.

    Avansa's own booking events are left out (the booking itself is already
    on the calendar view), as are cancelled events. Free, all-day and declined
    events are kept but marked `busy=False`, matching what availability does.

    Read-only: unlike the adapter, this never drops the integration on an
    auth failure. It serves a GET, and the next booking write handles a dead
    integration the usual way.

    Args:
        session: Open session (reads the integration and Avansa's own event ids).
        business_id: The business whose calendar to read.
        start_utc, end_utc: The window to show (aware UTC; end exclusive).
        tz: The business's timezone, for all-day events.

    Returns:
        The events sorted by start, or None when Google Calendar isn't
        connected. At most `MAX_BUSY_EVENTS` events are read.

    Raises:
        GoogleCalendarReadError: Google couldn't be read. Logged at error
            level here; the caller shows the owner a banner rather than an
            empty calendar that looks complete.
    """
    integration = await session.scalar(
        select(Integration).where(
            Integration.business_id == business_id, Integration.provider == EXTERNAL_SYSTEM
        )
    )
    if integration is None:
        return None
    avansa_event_ids = await _avansa_event_ids(session, business_id)
    try:
        events = await asyncio.to_thread(_list_calendar_events, integration, start_utc, end_utc)
    except RefreshError as exc:
        log.error("Google calendar view read failed (auth) for business %s: %s", business_id, exc)
        raise GoogleCalendarReadError(str(exc), needs_reconnect=True) from exc
    except Exception as exc:
        log.error("Google calendar view read failed for business %s: %s", business_id, exc)
        raise GoogleCalendarReadError(str(exc), needs_reconnect=False) from exc

    items = []
    for event in events:
        if event.get("id") in avansa_event_ids or event.get("status") == "cancelled":
            continue
        window = _event_window(event, tz)
        if window is None:
            continue
        items.append(
            GoogleCalendarItem(
                id=event.get("id", ""),
                title=event.get("summary") or "Busy",
                start=window[0],
                end=window[1],
                all_day="date" in event.get("start", {}),
                busy=_blocks_time(event, avansa_event_ids=set()),
                html_link=event.get("htmlLink"),
            )
        )
    return sorted(items, key=lambda item: item.start)


# Keys from intake_json that are shown in dedicated fields — skip them in the details block.
_INTAKE_HEADER_KEYS = {"service_type", "urgency", "address"}


def _extract_meeting_url(event: dict) -> str | None:
    """Pull the video-call link out of a created GCal event.

    Prefers the top-level ``hangoutLink`` (set once Google provisions the Meet
    room); falls back to the conferenceData video entry point. Returns None when
    no conference was attached or it's still provisioning.
    """
    link = event.get("hangoutLink")
    if link:
        return link
    conference = event.get("conferenceData") or {}
    for entry in conference.get("entryPoints", []):
        if entry.get("entryPointType") == "video" and entry.get("uri"):
            return entry["uri"]
    return None


def _event_body(
    booking: Booking,
    service_name: str | None,
    customer_name: str | None,
    customer_phone: str | None = None,
    address: str | None = None,
    intake_json: dict | None = None,
    conversation_summary: str | None = None,
    provider_name: str | None = None,
    with_conference: bool = False,
) -> dict:
    intake = intake_json or {}

    title = service_name or "Appointment"
    if customer_name:
        title = f"{title} for {customer_name}"
    if provider_name:
        # Provider prefix makes it easy to scan a shared calendar and see who's
        # on the job at a glance — owners explicitly asked for this.
        title = f"{provider_name} — {title}"

    location = address or intake.get("address") or None

    lines: list[str] = []

    # Header block
    if customer_name:
        contact = customer_name
        if customer_phone:
            contact += f"  |  {customer_phone}"
        lines.append(contact)
    urgency = intake.get("urgency")
    service_line = service_name or ""
    if urgency:
        service_line += f"  |  Urgency: {urgency}" if service_line else f"Urgency: {urgency}"
    if service_line:
        lines.append(service_line)
    if location:
        lines.append(f"Address: {location}")

    # Extra intake details (skip header keys, only include non-empty values)
    extra = {k: v for k, v in intake.items() if k not in _INTAKE_HEADER_KEYS and v not in (None, "")}
    if extra:
        lines.append("")
        lines.append("--- Details ---")
        for key, value in extra.items():
            label = key.replace("_", " ").capitalize()
            lines.append(f"{label}: {value}")

    # Conversation summary
    if conversation_summary:
        lines.append("")
        lines.append("--- Summary ---")
        lines.append(conversation_summary)

    # Footer
    lines.append("")
    lines.append(f"Booking ID: {booking.id}")
    lines.append("Managed by Avansa")

    body: dict = {
        "summary": title,
        "start": {"dateTime": booking.start_time.isoformat(), "timeZone": "UTC"},
        "end": {"dateTime": booking.end_time.isoformat(), "timeZone": "UTC"},
        "description": "\n".join(lines),
    }
    if location:
        body["location"] = location
    if with_conference:
        # Ask Google to mint a Meet room for this event. requestId must be
        # unique per create attempt; the link comes back as event["hangoutLink"]
        # once insert is called with conferenceDataVersion=1.
        body["conferenceData"] = {
            "createRequest": {
                "requestId": str(uuid.uuid4()),
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }
    return body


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
        """Open slots from the native walk, minus time blocked on the Google Calendar.

        Serves the dashboard's GET /availability. The AI's own availability
        path (app/agents/adapters/native.py) applies the same subtraction.
        """
        slots = await self._native.get_availability(request)
        business = await self.session.get(Business, self.business_id)
        tz = pytz.timezone(business.timezone if business else "America/Los_Angeles")
        busy = await google_busy_windows(
            self.session, self.business_id, request.date_from, request.date_to, tz
        )
        return [
            slot
            for slot in slots
            if not any(
                busy_start < slot.end_time and busy_end > slot.start_time
                for busy_start, busy_end in busy
            )
        ]

    async def _handle_dead_integration(self, exc: RefreshError) -> None:
        """The Google refresh token is revoked/expired — the integration is dead.

        Drops the Integration row so the Settings page reflects "not connected"
        and the factory routes future bookings through the native adapter.
        Past bookings are intentionally left alone:

          * ``synced`` rows: the GCal events still exist on Google's side —
            revoking a refresh token doesn't delete past events — so the
            historical link remains accurate.
          * ``error`` rows: keeping the error state (and its
            ``sync_error_reason``) is exactly what the owner needs to see so
            they can reconnect or manually add the appointment to their
            calendar. Silently flipping these to "synced/native" would hide a
            real trust-breaking gap (PRD §11).

        The just-failed booking is *not* mutated here — the caller marks it
        with the appropriate ``sync_status``/``sync_error_reason`` so the
        bookkeeping varies by operation (create vs cancel vs reschedule).

        The push subscription is intentionally not stopped — we have no
        working credentials to call ``channels.stop``, and Google expires
        orphan channels on its own.
        """
        log.warning(
            "Google Calendar integration auth failed for business %s — marking integration dead: %s",
            self.business_id, exc,
        )
        await self.session.delete(self.integration)
        await self.session.flush()

    async def _build_event_body_from_db(
        self, booking: Booking, with_conference: bool = False
    ) -> dict:
        """Rebuild the event body for an existing booking from current DB state.

        Used on both create and post-call re-sync, so the GCal description picks
        up the latest conversation_summary even when it was generated after the
        original booking event was created (the common case for voice calls,
        where transcript messages don't land in the DB until end-of-call).

        ``with_conference`` only matters on create — sync_event_metadata patches
        title/description/location and never the conferenceData, so a Meet room
        provisioned at create time is left untouched.
        """
        customer = await self.session.get(Customer, booking.customer_id) if booking.customer_id else None
        svc = await self.session.get(ServiceCatalogItem, booking.service_id) if booking.service_id else None
        lead = await self.session.get(Lead, booking.lead_id) if booking.lead_id else None
        provider = await self.session.get(Provider, booking.provider_id) if booking.provider_id else None
        return _event_body(
            booking,
            service_name=svc.name if svc else None,
            customer_name=customer.name if customer else None,
            customer_phone=customer.phone if customer else None,
            address=(lead.intake_json.get("address") if lead else None) or (customer.address if customer else None),
            intake_json=lead.intake_json if lead else None,
            conversation_summary=lead.conversation_summary if lead else None,
            provider_name=provider.name if provider else None,
            with_conference=with_conference,
        )

    async def _create_event_for_booking(self, booking: Booking) -> None:
        """Create the Google Calendar event for an existing booking row and
        stamp the sync outcome (external_booking_id / meeting_url / sync_status /
        sync_error_reason) onto it.

        Shared by create_booking (fresh booking) and resync_booking (retry after
        a prior failure or a reconnect). Never raises — every failure mode lands
        as sync_status="error" with a human-readable reason, mirroring the
        trust/fallback contract (PRD §11): a booking is always persisted, the
        owner always sees why it didn't reach the calendar.
        """
        booking.external_system = EXTERNAL_SYSTEM
        booking.sync_status = "pending"

        business = await self.session.get(Business, self.business_id)
        with_conference = business_video_meeting_enabled(business)

        try:
            gcal_service = _build_service(self.integration)
            body = await self._build_event_body_from_db(booking, with_conference=with_conference)
            # conferenceDataVersion=1 is required for Google to honor the
            # conferenceData.createRequest and mint a Meet room.
            insert_kwargs = {"conferenceDataVersion": 1} if with_conference else {}
            event = (
                gcal_service.events()
                .insert(calendarId=self._calendar_id, body=body, **insert_kwargs)
                .execute()
            )
            booking.external_booking_id = event["id"]
            if with_conference:
                booking.meeting_url = _extract_meeting_url(event)
            booking.sync_status = "synced"
            booking.sync_error_reason = None
        except RefreshError as exc:
            booking.sync_status = "error"
            booking.sync_error_reason = TOKEN_REVOKED_REASON
            await self._handle_dead_integration(exc)
        except HttpError as exc:
            log.error("Google Calendar create failed for booking %s: %s", booking.id, exc)
            booking.sync_status = "error"
            booking.sync_error_reason = f"Google Calendar sync failed: {exc.reason or 'unknown error'}"
        except Exception as exc:
            log.error("Unexpected error syncing booking %s to GCal: %s", booking.id, exc)
            booking.sync_status = "error"
            booking.sync_error_reason = f"Google Calendar sync failed: {exc}"

        await self.session.flush()

    async def create_booking(self, payload: BookingPayload) -> BookingResult:
        # Create in DB first (native handles overlap check and row insertion).
        native_result = await self._native.create_booking(payload)

        booking = await self.session.get(Booking, native_result.booking_id)
        if booking is None:
            return native_result  # shouldn't happen

        await self._create_event_for_booking(booking)
        return BookingResult(
            booking_id=booking.id,
            external_system=EXTERNAL_SYSTEM,
            external_booking_id=booking.external_booking_id,
            sync_status=booking.sync_status,
        )

    async def resync_booking(self, booking_id: UUID) -> BookingResult:
        """Retry syncing a booking to Google Calendar after a prior failure.

        Used by the "Retry sync" action: when a booking errored (commonly a
        dead refresh token that auto-disconnected the integration) the event was
        never created, so external_booking_id is null. Once the owner reconnects
        Google, this re-creates the event. If the event already exists
        (external_booking_id set) we patch its metadata instead of creating a
        duplicate.
        """
        booking = await self.session.get(Booking, booking_id)
        if booking is None or booking.business_id != self.business_id:
            raise LookupError(f"Booking {booking_id} not found")

        if booking.external_booking_id:
            # Already on the calendar — refresh title/description rather than
            # creating a second event.
            await self.sync_event_metadata(booking_id)
        else:
            await self._create_event_for_booking(booking)

        return BookingResult(
            booking_id=booking.id,
            external_system=EXTERNAL_SYSTEM,
            external_booking_id=booking.external_booking_id,
            sync_status=booking.sync_status,
        )

    async def sync_event_metadata(self, booking_id: UUID) -> bool:
        """Patch the GCal event's title/description/location from current DB state.

        Used after end-of-call summary regeneration so the calendar event picks
        up the conversation_summary that wasn't available when the event was
        first created. Returns True if a patch was sent successfully.
        """
        booking = await self.session.get(Booking, booking_id)
        if booking is None or not booking.external_booking_id:
            return False
        try:
            body = await self._build_event_body_from_db(booking)
            patch = {
                "summary": body["summary"],
                "description": body["description"],
            }
            if "location" in body:
                patch["location"] = body["location"]
            gcal_service = _build_service(self.integration)
            gcal_service.events().patch(
                calendarId=self._calendar_id,
                eventId=booking.external_booking_id,
                body=patch,
            ).execute()
            booking.sync_status = "synced"
            booking.sync_error_reason = None
            await self.session.flush()
            return True
        except RefreshError as exc:
            booking.sync_status = "error"
            booking.sync_error_reason = TOKEN_REVOKED_REASON
            await self._handle_dead_integration(exc)
            return False
        except HttpError as exc:
            log.error("Google Calendar metadata sync failed for booking %s: %s", booking_id, exc)
            booking.sync_status = "error"
            booking.sync_error_reason = f"Google Calendar sync failed: {exc.reason or 'unknown error'}"
            await self.session.flush()
            return False
        except Exception as exc:
            log.error("Unexpected error syncing GCal metadata for booking %s: %s", booking_id, exc)
            return False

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
            if payload.provider_id is not None:
                # The event title names the provider, so refresh it on a handover.
                body = await self._build_event_body_from_db(booking)
                patch["summary"] = body["summary"]
                patch["description"] = body["description"]
            service.events().patch(
                calendarId=self._calendar_id,
                eventId=booking.external_booking_id,
                body=patch,
            ).execute()
            booking.sync_status = "synced"
            booking.sync_error_reason = None
        except RefreshError as exc:
            booking.sync_status = "error"
            booking.sync_error_reason = TOKEN_REVOKED_REASON
            await self._handle_dead_integration(exc)
        except HttpError as exc:
            log.error("Google Calendar patch failed for booking %s: %s", booking_id, exc)
            booking.sync_status = "error"
            booking.sync_error_reason = f"Google Calendar sync failed: {exc.reason or 'unknown error'}"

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
            except RefreshError as exc:
                # Cancel succeeded locally — drop the dead integration so the
                # caller isn't left thinking sync still works. Booking row is
                # cancelled regardless.
                await self._handle_dead_integration(exc)
            except HttpError as exc:
                # 410 = already deleted in GCal — that's fine
                if exc.resp.status != 410:
                    log.error("Google Calendar delete failed for booking %s: %s", booking_id, exc)

        return result
