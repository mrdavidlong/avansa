"""Outbound SMS via Twilio, and the opt-out ledger that gates it.

A single shared Avansa-owned 10DLC number (`settings.twilio_from_number`) sends
for all pilot businesses. When Twilio credentials are unset (local dev) the send
is a structured-log no-op so call/chat flows never crash without Twilio wired.

Opt-outs live in the `sms_opt_outs` table, keyed on the (recipient, sender)
number pair the carrier itself enforces — see the `SmsOptOut` docstring for why
that key and not a flag on `Customer`. `send_sms` consults it on every send, so
the rule is enforced at the boundary rather than in each caller.

Test mode (`business_sms_test_mode`) is enforced here too. Every caller must say
whether the text goes to a business's customer (`customer_of=business`) or to
the business's own team (`customer_of=None`). The argument has no default, so a
new caller can't forget to choose. In test mode a customer text only goes out
when the number is on that business's Team & alerts list; anything else comes
back as status="suppressed_test_mode" and is logged, not sent.

Sending real traffic requires A2P 10DLC brand + campaign registration — see
docs/SMS_AND_FOLLOWUPS_SETUP.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

import httpx
import structlog
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import (
    ALL_SENDING_NUMBERS,
    AlertRecipient,
    Business,
    SmsOptOut,
    business_sms_test_mode,
)

log = structlog.get_logger()

_TWILIO_API_BASE = "https://api.twilio.com/2010-04-01"
# E.164: leading +, country code starting 1-9, total 8-15 digits.
_E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")


@dataclass
class SmsResult:
    ok: bool
    sid: str | None = None  # Twilio message SID on success
    # sent | skipped_no_creds | opted_out | suppressed_test_mode |
    # invalid_number | error
    status: str = "sent"
    error: str | None = None


def normalize_e164(raw: str) -> str | None:
    """Best-effort E.164 normalization for US-centric pilot numbers.

    Returns None when the input can't be coerced into a plausible E.164 number.
    """
    if not raw:
        return None
    digits = re.sub(r"[^\d+]", "", raw)
    if digits.startswith("+"):
        candidate = digits
    elif len(digits) == 10:  # bare US number
        candidate = f"+1{digits}"
    elif len(digits) == 11 and digits.startswith("1"):
        candidate = f"+{digits}"
    else:
        candidate = f"+{digits}"
    return candidate if _E164_RE.match(candidate) else None


def sms_creds_loaded() -> bool:
    """Whether all three Twilio creds needed to actually send are configured.

    Single source of the send-time guard (see send_sms). Used at startup to log
    cred presence so a prod skipped_no_creds is easy to diagnose — it tells you
    whether the process even sees the creds (deploy/env-scoping issue) versus a
    downstream carrier/registration problem. Never logs the secret values.
    """
    return bool(
        settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_from_number
    )


# ── Opt-out ledger ──────────────────────────────────────────────


async def is_opted_out(db: AsyncSession, phone: str, from_number: str | None) -> bool:
    """Whether `phone` has sent STOP for messages from `from_number`.

    Both numbers are normalized before comparison, so a customer record holding
    "(425) 555-0100" still matches an opt-out stored as "+14255550100".

    Matching is deliberately conservative — every ambiguity resolves toward NOT
    texting:
      - A wildcard row (ALL_SENDING_NUMBERS) blocks every sending number.
      - An unknown/unnormalizable `from_number` — Twilio unconfigured in dev —
        means we can't tell which number we'd send from, so ANY opt-out row for
        this phone blocks the send.

    Args:
        db: Active session.
        phone: Recipient number, any format.
        from_number: The Avansa number the message would come from, or None when
            that isn't known.

    Returns:
        True when the send must be suppressed.
    """
    normalized_to = normalize_e164(phone)
    if normalized_to is None:
        return False  # send_sms rejects unparseable destinations on its own

    query = select(SmsOptOut.id).where(SmsOptOut.phone == normalized_to)
    normalized_from = normalize_e164(from_number or "")
    if normalized_from is not None:
        query = query.where(SmsOptOut.from_number.in_([normalized_from, ALL_SENDING_NUMBERS]))

    return (await db.execute(query.limit(1))).first() is not None


async def record_opt_out(db: AsyncSession, phone: str, from_number: str | None) -> bool:
    """Record a STOP from `phone` against `from_number`. Idempotent.

    Args:
        db: Active session.
        phone: The number that sent STOP, any format.
        from_number: The Avansa number it was sent to, or None when the webhook
            didn't say — stored as ALL_SENDING_NUMBERS so the opt-out applies to
            every number rather than silently to none.

    Returns:
        True if a new row was written, False if this opt-out already existed.
    """
    normalized_to = normalize_e164(phone)
    if normalized_to is None:
        log.warning("sms.opt_out_invalid_number", phone=phone)
        return False

    normalized_from = normalize_e164(from_number or "") or ALL_SENDING_NUMBERS
    existing = await db.execute(
        select(SmsOptOut.id).where(
            SmsOptOut.phone == normalized_to,
            SmsOptOut.from_number == normalized_from,
        )
    )
    if existing.first() is not None:
        return False

    db.add(SmsOptOut(phone=normalized_to, from_number=normalized_from))
    await db.flush()
    return True


async def clear_opt_out(db: AsyncSession, phone: str, from_number: str | None) -> int:
    """Remove opt-outs for `phone` after a START. Returns the row count deleted.

    Clears both the row for this specific sending number and any wildcard row,
    so a START undoes an opt-out that was recorded before we knew which number
    it applied to. An unknown `from_number` clears every opt-out for the phone —
    the customer asked to hear from us again and we can't ask which number.
    """
    normalized_to = normalize_e164(phone)
    if normalized_to is None:
        log.warning("sms.opt_in_invalid_number", phone=phone)
        return 0

    query = select(SmsOptOut.id).where(SmsOptOut.phone == normalized_to)
    normalized_from = normalize_e164(from_number or "")
    if normalized_from is not None:
        query = query.where(SmsOptOut.from_number.in_([normalized_from, ALL_SENDING_NUMBERS]))

    # Collect ids first rather than reading rowcount off the DELETE: rowcount
    # isn't typed on the generic Result, and a START is rare enough that the
    # extra round-trip costs nothing.
    ids = (await db.execute(query)).scalars().all()
    if not ids:
        return 0

    await db.execute(delete(SmsOptOut).where(SmsOptOut.id.in_(ids)))
    await db.flush()
    return len(ids)


# ── Test mode ───────────────────────────────────────────────────


async def is_team_number(db: AsyncSession, business_id: UUID, phone: str) -> bool:
    """Whether `phone` belongs to someone on this business's Team & alerts list.

    The test-mode allowlist: the owner and testers add themselves to that list,
    so their own numbers still get real texts while every customer number is
    held back. Numbers are compared in E.164 form, so a list entry saved as
    "(425) 555-0100" matches "+14255550100".

    Args:
        db: Active session.
        business_id: The business whose list to check.
        phone: An E.164 number (send_sms normalizes before calling).

    Returns:
        True when a person on that business's list has this phone number.
    """
    rows = await db.execute(
        select(AlertRecipient.phone).where(
            AlertRecipient.business_id == business_id,
            AlertRecipient.phone.is_not(None),
        )
    )
    return any(normalize_e164(number or "") == phone for number in rows.scalars())


# ── Sending ─────────────────────────────────────────────────────


async def send_sms(
    db: AsyncSession,
    to: str,
    body: str,
    media_url: str | None = None,
    *,
    customer_of: Business | None,
) -> SmsResult:
    """Send one SMS from the shared Avansa number, honoring opt-outs and test mode.

    The opt-out and test-mode checks run before the credential check so the
    rules hold identically in dev (no Twilio wired) and prod: they are policy
    decisions, not delivery details.

    No-ops with a log line when Twilio creds aren't configured (dev), so the
    surrounding call/chat flow keeps working without Twilio wired up.

    Args:
        db: Active session, used to consult the opt-out ledger.
        to: Destination number, any format; normalized to E.164.
        body: Message text.
        media_url: Optional public URL of one attachment (e.g. a vCard),
            which makes the text an MMS.
        customer_of: The business when the recipient is one of its customers,
            or None when the text goes to a business's own team (alerts,
            transfer heads-ups, consent requests). Required, with no default,
            so every caller decides; a customer text from a business in test
            mode only reaches numbers on its Team & alerts list.

    Returns:
        SmsResult — only status="sent" means it actually went out.
        status="suppressed_test_mode" means test mode held it back (ok=False).
    """
    normalized = normalize_e164(to)
    if normalized is None:
        log.warning("sms.invalid_number", to=to)
        return SmsResult(ok=False, status="invalid_number", error=f"Invalid phone number: {to!r}")

    if await is_opted_out(db, normalized, settings.twilio_from_number):
        log.info("sms.skipped_opted_out", to=normalized)
        return SmsResult(ok=False, status="opted_out", error="Recipient opted out of SMS")

    if (
        customer_of is not None
        and business_sms_test_mode(customer_of)
        and not await is_team_number(db, customer_of.id, normalized)
    ):
        # Logged with the body so a tester can see exactly what would have gone out.
        log.info(
            "sms.suppressed_test_mode",
            business_id=str(customer_of.id),
            to=normalized,
            body=body,
        )
        return SmsResult(
            ok=False,
            status="suppressed_test_mode",
            error="Test mode is on: texts to customers aren't sent",
        )

    if not sms_creds_loaded():
        log.info("sms.skipped_no_creds", to=normalized, body_len=len(body))
        return SmsResult(ok=True, status="skipped_no_creds")

    account_sid = settings.twilio_account_sid
    auth_token = settings.twilio_auth_token
    from_number = settings.twilio_from_number

    url = f"{_TWILIO_API_BASE}/Accounts/{account_sid}/Messages.json"
    data = {"To": normalized, "From": from_number, "Body": body}
    if media_url:
        data["MediaUrl"] = media_url
    if settings.webhook_url:
        # Lets /api/v1/sms/status learn delivered/undelivered/failed after
        # Twilio accepts the message. Harmless when nothing is tracking this
        # sid (e.g. a booking link) — the endpoint just no-ops on unknown sids.
        data["StatusCallback"] = f"{settings.webhook_url}/api/v1/sms/status"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                url,
                data=data,
                auth=(account_sid, auth_token),
            )
        if resp.status_code >= 400:
            log.warning(
                "sms.send_failed",
                to=normalized,
                status_code=resp.status_code,
                response=resp.text[:500],
            )
            return SmsResult(
                ok=False, status="error", error=f"Twilio {resp.status_code}: {resp.text[:200]}"
            )
        sid = resp.json().get("sid")
        log.info("sms.sent", to=normalized, sid=sid, body_len=len(body))
        return SmsResult(ok=True, sid=sid, status="sent")
    except Exception as exc:
        log.warning("sms.send_error", to=normalized, error=str(exc))
        return SmsResult(ok=False, status="error", error=str(exc))
