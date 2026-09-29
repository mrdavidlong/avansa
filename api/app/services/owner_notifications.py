"""Real-time SMS alerts to the business owner for trust-critical events.

Reuses the same `send_sms` path used for customer-facing texts — same Twilio
number, same opt-out ledger, same no-op-without-creds behavior — just
addressed to the owner's own notification phone instead of a customer's.

Keep alert templates plain ASCII (hyphens, not em dashes or smart quotes). A
single non-GSM-7 character switches the whole SMS to UCS-2, cutting a segment
from 153 to 67 chars — that doubled segment count (and cost), and pushed a
link-bearing escalation alert past the Twilio trial cap (error 30044).
"""

from __future__ import annotations

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, business_notification_phone, business_notify_on
from app.services.sms import send_sms

log = structlog.get_logger()


async def notify_owner(db: AsyncSession, business: Business, event: str, body: str) -> None:
    """Best-effort SMS to the owner for `event`, if opted in and a phone is set.

    Never raises — a failed or skipped owner alert must not break the
    customer-facing flow that triggered it (escalation, booking, lead
    capture). Failures are logged, not surfaced to the caller.

    Args:
        db: Active session.
        business: The business whose owner to notify.
        event: One of app.models.NOTIFY_EVENTS — gates against the owner's
            per-event opt-in (business_notify_on).
        body: The SMS text to send.
    """
    phone = business_notification_phone(business)
    if phone is None or not business_notify_on(business, event):
        return
    try:
        result = await send_sms(db, phone, body)
        # "event" is structlog's own reserved kwarg for the log line's first
        # positional arg — naming ours the same collides ("multiple values for
        # argument 'event'"), so it's relabeled notify_event here only.
        log.info(
            "owner_notify.sent",
            business_id=str(business.id),
            notify_event=event,
            status=result.status,
        )
    except Exception as exc:
        log.warning(
            "owner_notify.error",
            business_id=str(business.id),
            notify_event=event,
            error=str(exc),
        )
