"""Outbound email via Resend, for owner alerts.

Why: an escalation text can fail (Twilio error 30044, a bad number, an
opted-out phone) and then the owner never hears that a customer is waiting.
Email is the second channel (docs/plans/escalation.md, Phase 1;
docs/plans/34-owner-alert-email-fallback.md).

Mirrors `app.services.sms.send_sms`: a raw REST call over httpx (no vendor
SDK), never raises, and is a logged no-op when credentials are unset (local
dev), so the flow that triggered it never breaks.

Sender: `settings.email_from`, e.g. "Avansa Alerts <alerts@business.avansa.ai>",
from the Front Office team's own Resend account, kept apart from the Avansa
assistant's (alerts carry our customers' customers' names and numbers).
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
import structlog

from app.core.config import settings

log = structlog.get_logger()

_RESEND_SEND_URL = "https://api.resend.com/emails"
# Seconds to wait for Resend before giving up; the alert path is best-effort.
_SEND_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class EmailResult:
    """What happened to one send. Only status="sent" means Resend accepted it."""

    status: str  # sent | skipped_no_creds | no_recipient | error
    id: str | None = None  # Resend's message id on success
    error: str | None = None  # a short reason when status is "error"


def email_creds_loaded() -> bool:
    """True when both the Resend key and a sender address are configured."""
    return bool(settings.resend_api_key and settings.email_from)


async def send_email(to: list[str], subject: str, text: str) -> EmailResult:
    """Send one plain-text email to `to`. Never raises.

    Args:
        to: Recipient addresses; blanks are dropped. An empty list sends nothing.
        subject: Subject line.
        text: Plain-text body.

    Returns:
        EmailResult: "sent" with Resend's id; "no_recipient" when `to` has no
        address; "skipped_no_creds" when Resend isn't configured; "error" with
        the reason for an HTTP or network failure.
    """
    recipients = [address.strip() for address in to if address and address.strip()]
    if not recipients:
        return EmailResult(status="no_recipient")
    if not email_creds_loaded():
        log.info("email.skipped_no_creds", recipients=len(recipients))
        return EmailResult(status="skipped_no_creds")
    payload = {"from": settings.email_from, "to": recipients, "subject": subject, "text": text}
    try:
        async with httpx.AsyncClient(timeout=_SEND_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                _RESEND_SEND_URL,
                json=payload,
                headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            )
    except Exception as exc:
        log.warning("email.send_error", error=str(exc))
        return EmailResult(status="error", error=str(exc) or type(exc).__name__)
    if resp.status_code >= 400:
        log.warning("email.send_failed", status_code=resp.status_code, response=resp.text[:500])
        return EmailResult(status="error", error=f"Resend {resp.status_code}: {resp.text[:200]}")
    message_id = resp.json().get("id")
    log.info("email.sent", id=message_id, recipients=len(recipients))
    return EmailResult(status="sent", id=message_id)
