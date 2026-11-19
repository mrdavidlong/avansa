"""Texts to a customer about changes the business made to their booking.

When an owner moves or cancels a booking (the Calendar, the booking page, or
the API), the customer would otherwise show up at the old time, or at all:
Avansa's Google events carry no attendees, so Google doesn't tell them either.
PRD §8's owner-edit flow says an edit notifies the customer; these are those
notices.

Only changes the business makes come through here. When a customer reschedules
or cancels with the AI on a call or chat, they already know.

Every text goes through `send_sms`, so the opt-out ledger applies.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.booking.native import _ensure_aware
from app.agents.tools.lead_tools import clean_customer_name
from app.agents.tools.tool_logger import write_tool_log
from app.models import Booking, Business, Customer
from app.services.sms import normalize_e164, send_sms

log = structlog.get_logger()

# Tool-log names for the audit row each attempt writes (sent or not).
MOVED_TEXT_LOG_NAME = "booking_moved_text"
CANCELLED_TEXT_LOG_NAME = "booking_cancelled_text"

# Statuses this module adds on top of send_sms's own (sent, opted_out,
# skipped_no_creds, invalid_number, error):
NO_PHONE = "no_phone"  # no customer, or no number on file
IN_PAST = "in_past"  # the (new) time has already passed: a record fix, not news to the customer
UNCHANGED = "unchanged"  # nothing changed: same start time, or the booking was already cancelled

US_E164_LENGTH = len("+14255550100")  # "+1" plus a 10-digit US number


def display_phone(raw: str) -> str:
    """A phone number the way a customer reads it in a text.

    US numbers become "(425) 555-0100"; anything else (international, or a
    value that isn't a plain number) is returned as stored, trimmed.

    Args:
        raw: The number as stored, e.g. "+14255550100" or "425-555-0100".

    Returns:
        The display form.
    """
    normalized = normalize_e164(raw)
    if normalized and normalized.startswith("+1") and len(normalized) == US_E164_LENGTH:
        digits = normalized[2:]
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return raw.strip()


def _when(moment: datetime, tz: ZoneInfo) -> tuple[str, str]:
    """(day, time) in the business's local time, e.g. ("Tue Nov 18", "11:00 AM")."""
    local = moment.astimezone(tz)
    return local.strftime("%a %b %-d"), local.strftime("%-I:%M %p")


def moved_text_body(
    business: Business,
    customer_name: str | None,
    old_start: datetime,
    new_start: datetime,
) -> str:
    """The text telling a customer their appointment moved.

    Says the day only once when the move stays on the same day, so the common
    "same day, later time" case reads naturally. Adds the business's phone when
    it has one, because inbound texts aren't a conversation yet and the
    customer needs a way to object.

    Args:
        business: The business, for its name, timezone and phone.
        customer_name: The customer's saved name, or None.
        old_start: The previous start (timezone-aware).
        new_start: The new start (timezone-aware).

    Returns:
        The message text, ending with the STOP opt-out line carriers expect.
    """
    tz = ZoneInfo(business.timezone)
    old_day, old_time = _when(old_start, tz)
    new_day, new_time = _when(new_start, tz)
    name = clean_customer_name(customer_name)
    greeting = f"Hi {name}, " if name else "Hi, "
    if old_day == new_day:
        change = f"on {new_day} from {old_time} to {new_time}"
    else:
        change = f"from {old_day} at {old_time} to {new_day} at {new_time}"
    call = (
        f" Questions? Call {display_phone(business.business_phone)}."
        if business.business_phone
        else ""
    )
    return (
        f"{greeting}{business.name} moved your appointment {change}.{call} "
        "Reply STOP to opt out."
    )


def cancelled_text_body(business: Business, customer_name: str | None, start: datetime) -> str:
    """The text telling a customer the business cancelled their appointment.

    Names the day and time so a customer with several bookings knows which one,
    and adds the business's phone (when it has one) so they can rebook.

    Args:
        business: The business, for its name, timezone and phone.
        customer_name: The customer's saved name, or None.
        start: The cancelled appointment's start (timezone-aware).

    Returns:
        The message text, ending with the STOP opt-out line carriers expect.
    """
    day, at = _when(start, ZoneInfo(business.timezone))
    name = clean_customer_name(customer_name)
    greeting = f"Hi {name}, " if name else "Hi, "
    call = (
        f" Questions or want to rebook? Call {display_phone(business.business_phone)}."
        if business.business_phone
        else ""
    )
    return (
        f"{greeting}{business.name} cancelled your appointment on {day} at {at}.{call} "
        "Reply STOP to opt out."
    )


async def _customer_phone(db: AsyncSession, booking: Booking) -> tuple[Customer, str] | None:
    """The booking's customer and their trimmed phone, or None when there's no number to text."""
    customer = await db.get(Customer, booking.customer_id) if booking.customer_id else None
    phone = (customer.phone or "").strip() if customer else ""
    if customer is None or not phone:
        return None
    return customer, phone


async def _business_of(db: AsyncSession, booking: Booking) -> Business:
    """The booking's business. Raises LookupError if missing (the FK makes that impossible)."""
    business = await db.get(Business, booking.business_id)
    if business is None:  # pragma: no cover — the FK guarantees it
        raise LookupError(f"Business {booking.business_id} not found for booking {booking.id}")
    return business


async def _send_and_audit(
    db: AsyncSession, business: Business, booking: Booking, phone: str, body: str, log_name: str
) -> str:
    """Send one booking text and write its audit row; returns send_sms's status.

    Never raises for a failed send: the booking change already happened, so the
    owner gets the status back and can tell the customer another way.
    """
    result = await send_sms(db, phone, body)
    await write_tool_log(
        db=db,
        business_id=str(business.id),
        tool_name=log_name,
        input_data={"booking_id": str(booking.id), "to": phone, "body": body},
        output_data={"status": result.status, "sid": result.sid},
        error=result.error,
    )
    log.info(
        "booking.customer_text",
        kind=log_name,
        business_id=str(business.id),
        booking_id=str(booking.id),
        status=result.status,
    )
    return result.status


async def text_customer_booking_moved(
    db: AsyncSession, booking: Booking, old_start: datetime
) -> str:
    """Text the booking's customer that the business moved it, and audit the attempt.

    Call after the move is saved.

    Args:
        db: Active session; the caller commits.
        booking: The booking after the move (start_time is the new start).
        old_start: Its start time before the move (timezone-aware).

    Returns:
        What happened: "sent", one of send_sms's other statuses (for example
        "opted_out" or "skipped_no_creds"), or NO_PHONE / IN_PAST /
        UNCHANGED when no text was attempted.
    """
    # Postgres hands back aware datetimes; SQLite (tests) may not.
    new_start = _ensure_aware(booking.start_time)
    old_start = _ensure_aware(old_start)
    if new_start == old_start:
        return UNCHANGED
    if new_start <= datetime.now(UTC):
        return IN_PAST

    found = await _customer_phone(db, booking)
    if found is None:
        return NO_PHONE
    customer, phone = found
    business = await _business_of(db, booking)
    body = moved_text_body(business, customer.name, old_start, new_start)
    return await _send_and_audit(db, business, booking, phone, body, MOVED_TEXT_LOG_NAME)


async def text_customer_booking_cancelled(
    db: AsyncSession, booking: Booking, was_cancelled: bool
) -> str:
    """Text the booking's customer that the business cancelled it, and audit the attempt.

    Call after the cancellation is saved.

    Args:
        db: Active session; the caller commits.
        booking: The cancelled booking.
        was_cancelled: Whether it was already cancelled before this request, so
            a repeated cancel (double click, retry) doesn't text twice.

    Returns:
        What happened: "sent", one of send_sms's other statuses, or
        UNCHANGED (already cancelled) / IN_PAST (the appointment time has
        passed, so cancelling it is a record fix) / NO_PHONE when no text
        was attempted.
    """
    if was_cancelled:
        return UNCHANGED
    start = _ensure_aware(booking.start_time)
    if start <= datetime.now(UTC):
        return IN_PAST

    found = await _customer_phone(db, booking)
    if found is None:
        return NO_PHONE
    customer, phone = found
    business = await _business_of(db, booking)
    body = cancelled_text_body(business, customer.name, start)
    return await _send_and_audit(db, business, booking, phone, body, CANCELLED_TEXT_LOG_NAME)
