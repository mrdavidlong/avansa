"""Real-time SMS alerts to the business owner for trust-critical events.

Reuses the same `send_sms` path used for customer-facing texts — same Twilio
number, same opt-out ledger, same no-op-without-creds behavior — just
addressed to the owner's own notification phone instead of a customer's.

Keep alert templates plain ASCII (hyphens, not em dashes or smart quotes). A
single non-GSM-7 character switches the whole SMS to UCS-2, cutting a segment
from 153 to 67 chars — that doubled segment count (and cost), and pushed a
link-bearing escalation alert past the Twilio trial cap (error 30044).

Every attempted alert is also recorded on the triggering conversation under
`state_json["owner_notifications"]` (see `OWNER_NOTIFICATIONS_KEY`), so the
conversation page can show the owner was texted. The recorded status is what
`send_sms` knew at send time: Twilio can still fail a message it accepted
(e.g. 30044), which only a delivery-status webhook would catch.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    OWNER_NOTIFICATIONS_KEY,
    Business,
    Conversation,
    business_notification_phone,
    business_notify_on,
)
from app.services.sms import send_sms

log = structlog.get_logger()


async def notify_owner(
    db: AsyncSession,
    business: Business,
    event: str,
    body: str,
    conversation_id: str | None = None,
) -> None:
    """Best-effort SMS to the owner for `event`, if opted in and a phone is set.

    A failed or skipped SMS never raises — it must not break the
    customer-facing flow that triggered it (escalation, booking, lead
    capture). Failures are logged and recorded in the conversation trace, not
    surfaced to the caller.

    Args:
        db: Active session.
        business: The business whose owner to notify.
        event: One of app.models.NOTIFY_EVENTS — gates against the owner's
            per-event opt-in (business_notify_on).
        body: The SMS text to send.
        conversation_id: The conversation that triggered the alert, as held in
            `current_conversation_id` — may be None or a non-UUID Vapi call id,
            in which case the alert is sent but not recorded on a conversation.
    """
    phone = business_notification_phone(business)
    if phone is None or not business_notify_on(business, event):
        return
    record: dict[str, str | None] = {
        "event": event,
        "to": phone,
        "sent_at": datetime.now(UTC).isoformat(),
    }
    try:
        result = await send_sms(db, phone, body)
        record.update(status=result.status, sid=result.sid, error=result.error)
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
        record.update(status="error", sid=None, error=str(exc))
        log.warning(
            "owner_notify.error",
            business_id=str(business.id),
            notify_event=event,
            error=str(exc),
        )
    await _record_on_conversation(db, business, conversation_id, record)


async def _record_on_conversation(
    db: AsyncSession,
    business: Business,
    conversation_id: str | None,
    record: dict[str, str | None],
) -> None:
    """Append `record` to the conversation's owner-alert trace, if resolvable.

    Also best-effort: a missing/foreign conversation just skips the trace. The
    business check keeps one tenant's alert off another tenant's conversation.
    """
    if not conversation_id:
        return
    try:
        conv = await db.get(Conversation, UUID(conversation_id))
    except ValueError:
        return  # Vapi's raw call id when conversation resolution failed upstream
    if conv is None or conv.business_id != business.id:
        return
    state = dict(conv.state_json or {})
    # Reassign rather than mutate in place: state_json is a plain JSONB column,
    # so SQLAlchemy only sees the change when the attribute itself is replaced.
    state[OWNER_NOTIFICATIONS_KEY] = [*state.get(OWNER_NOTIFICATIONS_KEY, []), record]
    conv.state_json = state
    # Flush now so a later db.refresh(conv) in the calling tool can't discard it.
    await db.flush()
