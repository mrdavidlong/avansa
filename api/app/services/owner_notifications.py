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
(e.g. 30044), which the delivery-status webhook reports to
`record_delivery_status`.

Email fallback: for the events in `FALLBACK_EVENTS` (escalations), when the
text can't reach the owner (no alert phone set, a send-time failure, or a
later failed/undelivered callback), the same alert is emailed to the
business's owner logins and the attempt is recorded on the same trace entry
as `fallback_*` fields (docs/plans/escalation.md, Phase 1).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    FALLBACK_EVENTS,
    OWNER_NOTIFICATIONS_KEY,
    AlertRecipient,
    Business,
    Conversation,
    EscalationClaimLink,
    SmsDeliveryReceipt,
    User,
    business_notify_on,
)
from app.services.alert_recipients import can_email, can_text, list_recipients
from app.services.claims import create_claim_link
from app.services.email import send_email
from app.services.sms import send_sms

log = structlog.get_logger()

# Twilio MessageStatus values that are final — once an alert reaches one of
# these, a later (possibly out-of-order) callback must never overwrite it.
_TERMINAL_DELIVERY_STATUSES = frozenset({"delivered", "undelivered", "failed"})
# send_sms statuses that mean the text certainly didn't reach the owner.
# skipped_no_creds is left out on purpose: it's the normal local-dev state.
_SEND_TIME_FAILURES = frozenset({"error", "invalid_number", "opted_out"})
# Twilio delivery statuses that mean an accepted text never arrived.
_DELIVERY_FAILURES = frozenset({"undelivered", "failed"})
# Send statuses that count as "the alert reached someone". skipped_no_creds
# counts: in local dev nothing is configured, and that's not a failure to
# fall back from.
_REACHED_STATUSES = frozenset({"sent", "skipped_no_creds"})
# Every alert channel; the default for notify_owner.
ALL_CHANNELS: frozenset[str] = frozenset({"sms", "email"})
# Email subject line per event (after the business name).
_EVENT_SUBJECTS: dict[str, str] = {
    "escalation": "a customer needs a callback",
    "booking": "new booking",
    "lead": "new lead",
    "every_conversation": "new conversation",
}


async def notify_owner(
    db: AsyncSession,
    business: Business,
    event: str,
    body: str,
    conversation_id: str | None = None,
    *,
    claim_conversation: Conversation | None = None,
    channels: frozenset[str] = ALL_CHANNELS,
) -> None:
    """Best-effort alert for `event` to everyone on the business's alert list.

    Texts every person who can be texted (SMS on, number on file, replied
    YES) and emails every person who chose email, all at once. For an
    escalation that reached nobody (no one on the list, or every text failed
    at send time), it falls back to emailing the owner logins.

    Never raises: a failed send must not break the customer-facing flow that
    triggered it (escalation, booking, lead capture). Each attempt is logged
    and recorded on the conversation's alert trace.

    Args:
        db: Active session.
        business: The business whose team to alert.
        event: One of app.models.NOTIFY_EVENTS; gated by the business's
            per-event setting (business_notify_on).
        body: The alert text (plain ASCII; see the module docstring).
        conversation_id: The conversation that triggered the alert, as held in
            `current_conversation_id`. May be None or a non-UUID Vapi call id,
            in which case the alert is sent but not recorded on a conversation.
        claim_conversation: For an escalation, the escalated conversation:
            each person's text and email then ends with their own "Take it"
            claim link (app.services.claims). None sends `body` as is.
        channels: Which channels to use now ("sms", "email"). After hours a
            non-emergency goes out by email only and its texts are sent at
            opening (app.services.escalation_jobs).
    """
    if not business_notify_on(business, event):
        return
    recipients = await list_recipients(db, business.id)
    # Groups this alert's entries in the trace, so a later failed-delivery
    # callback can tell whether the same alert already reached someone else.
    alert_id = uuid4().hex
    records: list[dict[str, Any]] = []
    if "sms" in channels:
        for recipient in recipients:
            if can_text(recipient):
                text = await _with_claim_link(db, body, claim_conversation, recipient)
                records.append(await _text_one(db, business, event, text, recipient, alert_id))
    email_recipients = [r for r in recipients if can_email(r)] if "email" in channels else []
    if email_recipients and claim_conversation is not None:
        # Each person needs their own claim link, so one email each.
        for recipient in email_recipients:
            text = await _with_claim_link(db, body, claim_conversation, recipient)
            records.append(await _email_list(business, event, text, [recipient], alert_id))
    elif email_recipients:
        records.append(await _email_list(business, event, body, email_recipients, alert_id))

    reached = any(record.get("status") in _REACHED_STATUSES for record in records)
    if event in FALLBACK_EVENTS and not reached:
        # Nobody on the list could be reached: an escalation must still reach
        # someone. The fallback rides on the first failed text's entry, or on
        # a "no_phone" entry when no text was even attempted.
        failed_text = next((r for r in records if r.get("channel") == "sms"), None)
        if failed_text is None:
            failed_text = {
                "alert_id": alert_id,
                "event": event,
                "channel": "sms",
                "recipient": None,
                "to": None,
                "sent_at": datetime.now(UTC).isoformat(),
                "status": "no_phone",
                "sid": None,
                "error": None,
                "body": body,
            }
            records.insert(0, failed_text)
        failed_text.update(await _email_fallback(db, business, failed_text, claim_conversation))
    for record in records:
        await _record_on_conversation(db, business, conversation_id, record)


async def _with_claim_link(
    db: AsyncSession,
    body: str,
    claim_conversation: Conversation | None,
    recipient: AlertRecipient | None,
) -> str:
    """`body` plus this person's own "Take it" link, when the alert is for an escalation."""
    if claim_conversation is None:
        return body
    return f"{body} Take it: {await create_claim_link(db, claim_conversation, recipient)}"


async def notify_claimed(
    db: AsyncSession,
    business: Business,
    conversation: Conversation,
    claimer_link: EscalationClaimLink,
    customer_name: str | None,
) -> None:
    """Tell everyone else who got this escalation's alert that it's been claimed.

    Texts each person who was sent a claim link for this conversation, other
    than the claimer, and who can still be texted. Recorded on the trace as
    event "claimed". Never raises.
    """
    rows = await db.scalars(
        select(EscalationClaimLink.recipient_id)
        .where(
            EscalationClaimLink.conversation_id == conversation.id,
            EscalationClaimLink.recipient_id.is_not(None),
        )
        .distinct()
    )
    alerted_ids = {rid for rid in rows.all() if rid != claimer_link.recipient_id}
    if not alerted_ids:
        return
    recipients = [r for r in await list_recipients(db, business.id) if r.id in alerted_ids]
    who = customer_name or "the customer"
    body = f"{business.name}: {claimer_link.recipient_name} is handling {who}. No need to call."
    alert_id = uuid4().hex
    for recipient in recipients:
        if can_text(recipient):
            record = await _text_one(db, business, "claimed", body, recipient, alert_id)
            await _record_on_conversation(db, business, str(conversation.id), record)


async def _text_one(
    db: AsyncSession,
    business: Business,
    event: str,
    body: str,
    recipient: AlertRecipient,
    alert_id: str,
) -> dict[str, Any]:
    """Text one person on the list; returns their trace entry (never raises)."""
    record: dict[str, Any] = {
        "alert_id": alert_id,
        "event": event,
        "channel": "sms",
        "recipient": recipient.name,
        "to": recipient.phone,
        "sent_at": datetime.now(UTC).isoformat(),
        # Kept so a later failed-delivery callback can email the same text.
        "body": body,
    }
    try:
        result = await send_sms(db, recipient.phone or "", body, customer_of=None)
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
    return record


async def _email_list(
    business: Business,
    event: str,
    body: str,
    recipients: list[AlertRecipient],
    alert_id: str,
) -> dict[str, Any]:
    """Email the alert to everyone who chose email, in one message; returns its trace entry."""
    addresses = [recipient.email or "" for recipient in recipients]
    subject = f"{business.name}: {_EVENT_SUBJECTS.get(event, 'Avansa alert')}"
    result = await send_email(addresses, subject, body)
    return {
        "alert_id": alert_id,
        "event": event,
        "channel": "email",
        "recipient": ", ".join(recipient.name for recipient in recipients),
        "to": ", ".join(address for address in addresses if address),
        "sent_at": datetime.now(UTC).isoformat(),
        "status": result.status,
        "sid": None,
        "error": result.error,
    }


async def _owner_emails(db: AsyncSession, business_id: UUID) -> list[str]:
    """Login emails of this business's owners (role "owner"), never another business's or staff."""
    rows = await db.scalars(
        select(User.email).where(User.business_id == business_id, User.role == "owner")
    )
    return [email for email in rows.all() if email]


def _fallback_reason(record: dict[str, Any]) -> str:
    """Why the text didn't reach the owner, in a few plain words for the email."""
    if record.get("status") == "no_phone":
        return "nobody on your alert list can get texts yet (add a phone, or ask them to reply YES)"
    if record.get("delivery_status") in _DELIVERY_FAILURES:
        code = record.get("delivery_error_code")
        return f"the carrier reported it {record['delivery_status']}" + (
            f" (error {code})" if code else ""
        )
    return {
        "invalid_number": "the alert phone number in Settings isn't a valid number",
        "opted_out": "the alert phone number has opted out of texts (replied STOP)",
    }.get(str(record.get("status")), "the text couldn't be sent")


async def _email_fallback(
    db: AsyncSession,
    business: Business,
    record: dict[str, Any],
    claim_conversation: Conversation | None = None,
) -> dict[str, Any]:
    """Email the alert to the owners because its text didn't reach them; returns the fallback_* fields.

    Never raises: like the SMS, it must not break the flow that triggered it.

    Args:
        db: Active session (to look up owner emails).
        business: The alert's business.
        record: The alert's trace entry: its "body", "to", and send or
            delivery status explain what failed.
        claim_conversation: The escalated conversation, when still open: the
            email then carries an owner claim link.

    Returns:
        Fields to merge into the trace entry: fallback_channel ("email"),
        fallback_to (addresses), fallback_status (an EmailResult status),
        fallback_error, and fallback_at (ISO time).
    """
    recipients = await _owner_emails(db, business.id)
    alert_text = record.get("body") or "A customer escalation needs your attention. Open the Inbox."
    if claim_conversation is not None and " Take it: " not in alert_text:
        alert_text = await _with_claim_link(db, alert_text, claim_conversation, None)
    phone_line = f" to {record['to']}" if record.get("to") else ""
    text = (
        f"{alert_text}\n\n"
        f"We tried to text this alert{phone_line}, but it didn't reach you: {_fallback_reason(record)}. "
        "You can check your alert list in Settings > Team & alerts."
    )
    subject = f"{business.name}: a customer needs a callback (alert text didn't reach you)"
    try:
        result = await send_email(recipients, subject, text)
        status, error = result.status, result.error
    except Exception as exc:  # send_email never raises; this is belt and braces
        status, error = "error", str(exc)
    log.info(
        "owner_notify.email_fallback",
        business_id=str(business.id),
        status=status,
        recipients=len(recipients),
    )
    return {
        "fallback_channel": "email",
        "fallback_to": recipients,
        "fallback_status": status,
        "fallback_error": error,
        "fallback_at": datetime.now(UTC).isoformat(),
    }


async def _record_on_conversation(
    db: AsyncSession,
    business: Business,
    conversation_id: str | None,
    record: dict[str, Any],
) -> None:
    """Append `record` to the conversation's owner-alert trace, if resolvable.

    Also best-effort: a missing/foreign conversation just skips the trace. The
    business check keeps one tenant's alert off another tenant's conversation.
    """
    if not conversation_id:
        return
    try:
        conv_id = UUID(conversation_id)
    except ValueError:
        return  # Vapi's raw call id when conversation resolution failed upstream
    # Locked so a concurrent delivery-status callback (record_delivery_status,
    # below) can't read-modify-write the same state_json blob between our read
    # and write and silently lose one side's update.
    conv = (
        await db.execute(select(Conversation).where(Conversation.id == conv_id).with_for_update())
    ).scalar_one_or_none()
    if conv is None or conv.business_id != business.id:
        return
    state = dict(conv.state_json or {})
    # Reassign rather than mutate in place: state_json is a plain JSONB column,
    # so SQLAlchemy only sees the change when the attribute itself is replaced.
    state[OWNER_NOTIFICATIONS_KEY] = [*state.get(OWNER_NOTIFICATIONS_KEY, []), record]
    conv.state_json = state
    if record.get("sid"):
        # Lets a later Twilio status callback (which only carries the sid) find
        # its way back to this conversation's alert trace.
        db.add(SmsDeliveryReceipt(sid=record["sid"], conversation_id=conv.id))
    # Flush now so a later db.refresh(conv) in the calling tool can't discard it.
    await db.flush()


def _alert_already_covered(notifications: list[dict[str, Any]], failed: dict[str, Any]) -> bool:
    """True when the alert `failed` belongs to already reached someone, or already fell back to email.

    One alert goes to several people. If Tom's text failed but Sara's was
    delivered, or the owners were already emailed for it, another email adds
    nothing. Entries from before alerts had an `alert_id` count only themselves.
    """
    if failed.get("fallback_status"):
        return True
    alert_id = failed.get("alert_id")
    if alert_id is None:
        return False
    siblings = [n for n in notifications if n.get("alert_id") == alert_id and n is not failed]
    return any(
        n.get("fallback_status")
        or n.get("delivery_status") == "delivered"
        or (n.get("channel") == "email" and n.get("status") == "sent")
        for n in siblings
    )


async def record_delivery_status(
    db: AsyncSession,
    sid: str,
    delivery_status: str,
    error_code: str | None,
) -> bool:
    """Apply a Twilio status callback to the matching owner-alert record.

    Args:
        db: Active session.
        sid: Twilio MessageSid from the callback.
        delivery_status: Twilio MessageStatus (queued|sent|delivered|undelivered|failed|...).
        error_code: Twilio ErrorCode, e.g. "30044", or None.

    Returns:
        True if a matching alert was updated, False for an unknown sid (a
        customer-facing send, or one from before this feature shipped) or a
        conversation that no longer has a matching entry.
    """
    receipt = (
        await db.execute(select(SmsDeliveryReceipt).where(SmsDeliveryReceipt.sid == sid))
    ).scalar_one_or_none()
    if receipt is None:
        return False

    conv = (
        await db.execute(
            select(Conversation).where(Conversation.id == receipt.conversation_id).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None:
        return False

    state = dict(conv.state_json or {})
    notifications = state.get(OWNER_NOTIFICATIONS_KEY, [])
    updated_notifications: list[dict] = []
    updated = False
    for entry in notifications:
        if entry.get("sid") != sid:
            updated_notifications.append(entry)
            continue
        # Twilio callbacks can arrive out of order; never let a later one
        # regress a terminal status back to an earlier in-flight one.
        if entry.get("delivery_status") in _TERMINAL_DELIVERY_STATUSES:
            return True
        # Build a new dict rather than mutating `entry` in place: it's the same
        # object referenced by state["owner_notifications"], so an in-place
        # mutation would make the "old" value SQLAlchemy compares against
        # equal the "new" one, and it would skip the UPDATE entirely.
        new_entry = {
            **entry,
            "delivery_status": delivery_status,
            "delivery_error_code": error_code,
            "delivery_status_at": datetime.now(UTC).isoformat(),
        }
        # Accepted, then never arrived: email it, once. The terminal-status
        # guard above plus the fallback_status check keep Twilio's retries from
        # sending a second email. The row lock is held across one short HTTP
        # call, which is fine at pilot volume.
        if (
            delivery_status in _DELIVERY_FAILURES
            and entry.get("event") in FALLBACK_EVENTS
            and not _alert_already_covered(notifications, entry)
        ):
            business = await db.get(Business, conv.business_id)
            if business is not None:
                still_open = (
                    conv.escalation_status == "needs_review" and conv.escalation_handled_at is None
                )
                new_entry.update(
                    await _email_fallback(db, business, new_entry, conv if still_open else None)
                )
        updated_notifications.append(new_entry)
        updated = True

    if not updated:
        return False

    state[OWNER_NOTIFICATIONS_KEY] = updated_notifications
    conv.state_json = state
    await db.flush()
    return True
