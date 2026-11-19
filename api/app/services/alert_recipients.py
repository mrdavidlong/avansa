"""The people on a business's alert list, and their consent to get texts.

Why consent: alerts come from Avansa's shared number, and carriers (A2P
10DLC) require that each person agreed to get texts from it. The owner
types in a dispatcher's or tech's number; that person hasn't agreed to
anything yet. So a new number gets one text, "Reply YES to get alerts", and
no alert texts until they do (docs/plans/escalation.md, "Staff consent").

The same text carries a contact card. A live transfer (Phase 3) and every
alert come from Avansa numbers, and an unknown number ringing at 2am usually
goes unanswered, so we ask people to save it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import AlertRecipient, Business
from app.services.sms import SmsResult, normalize_e164, send_sms

log = structlog.get_logger()


async def list_recipients(db: AsyncSession, business_id: UUID) -> list[AlertRecipient]:
    """This business's alert list, in order (position, then when added)."""
    rows = await db.scalars(
        select(AlertRecipient)
        .where(AlertRecipient.business_id == business_id)
        .order_by(AlertRecipient.position, AlertRecipient.created_at)
    )
    return list(rows.all())


def can_text(recipient: AlertRecipient) -> bool:
    """True when this person gets alert texts: SMS on, a number on file, and they replied YES."""
    return bool(recipient.sms_enabled and recipient.phone and recipient.sms_consent == "granted")


def can_email(recipient: AlertRecipient) -> bool:
    """True when this person gets alert emails: email on and an address on file."""
    return bool(recipient.email_enabled and recipient.email)


def contact_card_url(business_id: UUID) -> str | None:
    """Public URL of the business's vCard (the numbers alerts and transfers come from), or None without WEBHOOK_URL."""
    if not settings.webhook_url:
        return None
    return f"{settings.webhook_url.rstrip('/')}/api/v1/alerts/{business_id}/contact.vcf"


def _vcard_escape(value: str) -> str:
    """Escape a vCard text value (RFC 6350 §3.4): backslash, comma, semicolon, newline."""
    return value.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def contact_card(business: Business) -> str:
    """A vCard 3.0 naming the Avansa numbers this business's alerts and transfers come from.

    Includes the shared alert-texting number and the business's own AI line
    (settings_json.vapi_phone_number), when each is set.
    """
    name = _vcard_escape(f"Avansa - {business.name} Alerts")
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"FN:{name}", f"N:{name};;;;"]
    numbers: list[tuple[str, str]] = []  # (label, E.164 number)
    if settings.twilio_from_number:
        numbers.append(("Alert texts", settings.twilio_from_number))
    ai_line = (business.settings_json or {}).get("vapi_phone_number")
    if ai_line and ai_line != settings.twilio_from_number:
        numbers.append(("Calls and transfers", str(ai_line)))
    for label, number in numbers:
        lines.append(f"TEL;TYPE=CELL;TYPE=VOICE:{number}")
        lines.append(f"NOTE:{_vcard_escape(label)}: {number}")
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


def consent_request_text(business: Business, recipient: AlertRecipient) -> str:
    """The "Reply YES" text a newly added person gets. Plain ASCII, like every alert."""
    return (
        f"Avansa: Hi {recipient.name}, {business.name} added you to its customer alerts "
        "(urgent callbacks and emergencies). Reply YES to get them. Save the attached "
        "contact so our calls get through. Msg & data rates may apply. Reply STOP to opt out."
    )


async def request_consent(
    db: AsyncSession, business: Business, recipient: AlertRecipient
) -> SmsResult | None:
    """Text this person the "Reply YES" request, with the contact card attached.

    Args:
        db: Active session (send_sms checks the opt-out ledger); the caller commits.
        business: Their business, named in the text.
        recipient: The person; needs a phone and SMS turned on.

    Returns:
        The send result, or None when there's nothing to text (no phone, SMS
        off, or already granted). Never raises: a failed send is logged and
        shown in Settings as "not sent".
    """
    if not recipient.phone or not recipient.sms_enabled or recipient.sms_consent == "granted":
        return None
    try:
        result = await send_sms(
            db,
            recipient.phone,
            consent_request_text(business, recipient),
            media_url=contact_card_url(business.id),
            customer_of=None,  # a team member, not a customer
        )
    except Exception as exc:
        log.warning(
            "alert_recipients.consent_request_error", recipient_id=str(recipient.id), error=str(exc)
        )
        return SmsResult(ok=False, status="error", error=str(exc))
    if result.status in ("sent", "skipped_no_creds"):
        recipient.consent_requested_at = datetime.now(UTC)
    log.info(
        "alert_recipients.consent_requested",
        recipient_id=str(recipient.id),
        status=result.status,
    )
    return result


async def record_consent_reply(db: AsyncSession, phone: str, granted: bool) -> list[str]:
    """Apply a YES (granted) or STOP (declined) from this phone to every alert list it's on.

    A number's owner speaks for that number, at every business that listed
    it. The caller commits.

    Args:
        db: Active session.
        phone: The texter's number, E.164 (as Twilio sends it).
        granted: True for YES/START, False for STOP.

    Returns:
        Names of the businesses whose lists changed, for the reply text.
    """
    rows = await db.scalars(select(AlertRecipient).where(AlertRecipient.phone == phone))
    recipients = list(rows.all())
    new_state = "granted" if granted else "declined"
    changed_business_ids = {r.business_id for r in recipients if r.sms_consent != new_state}
    for recipient in recipients:
        if recipient.sms_consent != new_state:
            recipient.sms_consent = new_state
            recipient.sms_consent_at = datetime.now(UTC)
    if not changed_business_ids:
        return []
    names = await db.scalars(select(Business.name).where(Business.id.in_(changed_business_ids)))
    await db.flush()
    return sorted(names.all())


async def is_alert_recipient(db: AsyncSession, phone: str) -> bool:
    """True when this phone (E.164, as Twilio sends it) is on any business's alert list."""
    found = await db.scalar(select(AlertRecipient.id).where(AlertRecipient.phone == phone).limit(1))
    return found is not None


def own_numbers(business: Business) -> set[str]:
    """The business's own lines and Avansa's numbers: never valid live-transfer targets.

    Many businesses forward unanswered calls on their main line to Avansa. A
    transfer to that line would ring, go unanswered, forward back to Avansa,
    and the AI would answer its own transfer (docs/plans/escalation.md, "No
    transfer loops").
    """
    raw = [
        business.business_phone,
        (business.settings_json or {}).get("vapi_phone_number"),
        settings.twilio_from_number,
        settings.live_transfer_bridge_number,
    ]
    return {number for number in (normalize_e164(str(r)) for r in raw if r) if number}
