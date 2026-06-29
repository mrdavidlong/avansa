"""Outbound SMS via Twilio.

A single shared Avansa-owned 10DLC number (`settings.twilio_from_number`) sends
for all pilot businesses. When Twilio credentials are unset (local dev) the send
is a structured-log no-op so call/chat flows never crash without Twilio wired.

Sending real traffic requires A2P 10DLC brand + campaign registration — see
docs/SMS_AND_FOLLOWUPS_SETUP.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx
import structlog

from app.core.config import settings

log = structlog.get_logger()

_TWILIO_API_BASE = "https://api.twilio.com/2010-04-01"
# E.164: leading +, country code starting 1-9, total 8-15 digits.
_E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")


@dataclass
class SmsResult:
    ok: bool
    sid: str | None = None  # Twilio message SID on success
    status: str = "sent"  # sent | skipped_no_creds | invalid_number | error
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
        settings.twilio_account_sid
        and settings.twilio_auth_token
        and settings.twilio_from_number
    )


async def send_sms(to: str, body: str) -> SmsResult:
    """Send one SMS from the shared Avansa number.

    No-ops with a log line when Twilio creds aren't configured (dev), so the
    surrounding call/chat flow keeps working without Twilio wired up.
    """
    normalized = normalize_e164(to)
    if normalized is None:
        log.warning("sms.invalid_number", to=to)
        return SmsResult(ok=False, status="invalid_number", error=f"Invalid phone number: {to!r}")

    if not sms_creds_loaded():
        log.info("sms.skipped_no_creds", to=normalized, body_len=len(body))
        return SmsResult(ok=True, status="skipped_no_creds")

    account_sid = settings.twilio_account_sid
    auth_token = settings.twilio_auth_token
    from_number = settings.twilio_from_number

    url = f"{_TWILIO_API_BASE}/Accounts/{account_sid}/Messages.json"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                url,
                data={"To": normalized, "From": from_number, "Body": body},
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
