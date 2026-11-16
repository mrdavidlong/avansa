"""Email to and from a business's customers, through Resend (Contacts M5).

Owner alerts have their own sender (`app/services/email.py`, `EMAIL_FROM`).
This module is for customer email: campaigns (M6) and the AI's replies to
customers who write back. It sends from `CUSTOMER_EMAIL_DOMAIN`, a domain kept
apart from the alert sender so campaign spam complaints can't hurt the
delivery of escalation alerts (a PRD §11 trust promise).

Addresses on that domain:
- From: "<Business name>" <messages@DOMAIN>
- Reply-To: reply+<token>@DOMAIN, where <token> is a random per-business
  value (`settings_json.email_reply_token`), so a reply reaches the right
  business and can't be guessed to inject mail into another business's Inbox.

The webhook-signature check, received-email fetch and HTML-to-text reader
mirror the Avansa assistant's (`avansa-assistant/api/app/services/email.py`),
already proven there.

Everything here is a logged no-op while CUSTOMER_EMAIL_DOMAIN / RESEND_API_KEY
are unset, so local dev and tests never send.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from email.utils import formataddr, parseaddr
from hashlib import sha256
from html.parser import HTMLParser
from typing import Any
from uuid import UUID

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.models import EMAIL_UNSUBSCRIBE_REASONS, Business, EmailUnsubscribe

log = structlog.get_logger()

_RESEND_SEND_URL = "https://api.resend.com/emails"
_RESEND_RECEIVED_URL = "https://api.resend.com/emails/receiving/{email_id}"
# Seconds to wait for Resend.
_TIMEOUT_SECONDS = 10.0
# How old a webhook's timestamp may be before it's refused (replay protection).
_WEBHOOK_TOLERANCE_SECONDS = 300
# The local part every business sends from on the customer email domain.
SENDER_LOCAL_PART = "messages"
# Reply addresses look like reply+<token>@domain.
_REPLY_LOCAL_RE = re.compile(r"^reply\+([a-z0-9]{8,32})$")
# settings_json key holding a business's reply-address token.
REPLY_TOKEN_KEY = "email_reply_token"


def customer_email_enabled() -> bool:
    """True when customer email can actually go out: a domain and a Resend key are set."""
    return bool(settings.customer_email_domain and settings.resend_api_key)


# ── Addresses ────────────────────────────────────────────────────


def ensure_reply_token(business: Business) -> str:
    """The business's reply-address token, created on first use. The caller commits.

    Random rather than derived from the business id, so knowing one
    business's address tells you nothing about another's.
    """
    settings_json = dict(business.settings_json or {})
    token = settings_json.get(REPLY_TOKEN_KEY)
    if not isinstance(token, str) or not token:
        token = secrets.token_hex(8)  # 16 lowercase hex characters
        settings_json[REPLY_TOKEN_KEY] = token
        business.settings_json = settings_json
        flag_modified(business, "settings_json")
    return token


def sender_address(business: Business) -> str:
    """The From header: the business's name on the shared customer email domain."""
    return formataddr((business.name, f"{SENDER_LOCAL_PART}@{settings.customer_email_domain}"))


def reply_address(business: Business) -> str:
    """The Reply-To address that routes a customer's reply back to this business's Inbox."""
    return f"reply+{ensure_reply_token(business)}@{settings.customer_email_domain}"


def reply_token_from_recipients(recipients: tuple[str, ...]) -> str | None:
    """The business token from the first reply+<token>@DOMAIN address among `recipients`, or None."""
    domain = (settings.customer_email_domain or "").lower()
    for address in recipients:
        local, _, address_domain = address.lower().partition("@")
        match = _REPLY_LOCAL_RE.match(local)
        if match and address_domain == domain:
            return match.group(1)
    return None


async def business_for_reply_token(db: AsyncSession, token: str) -> Business | None:
    """The business whose reply address carries `token`, or None."""
    return (
        await db.execute(
            select(Business).where(Business.settings_json[REPLY_TOKEN_KEY].as_string() == token)
        )
    ).scalar_one_or_none()


def bare_address(raw: str) -> str:
    """The address alone from "Jennie Lee <Jennie@Gmail.com>", lowercased; "" when there's none."""
    address = parseaddr(raw)[1].strip().lower()
    return address if "@" in address else ""


# ── Unsubscribe links and the unsubscribe list ───────────────────


class UnsubscribeLinkError(ValueError):
    """An unsubscribe link that isn't ours or was signed with an old secret."""


def _link_signature(business_id: UUID, email: str) -> str:
    if not settings.email_link_secret:
        raise UnsubscribeLinkError("EMAIL_LINK_SECRET is not set")
    message = f"{business_id}:{email.lower()}".encode()
    digest = hmac.new(settings.email_link_secret.encode(), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:18]).decode().rstrip("=")


def unsubscribe_token(business_id: UUID, email: str) -> str:
    """A token naming one address at one business, signed so it can't be edited to another address.

    Format: base64url("<business_id>:<email>") + "." + signature. Not secret
    (the address is readable), only unforgeable.

    Raises:
        UnsubscribeLinkError: EMAIL_LINK_SECRET is unset.
    """
    payload = (
        base64.urlsafe_b64encode(f"{business_id}:{email.lower()}".encode()).decode().rstrip("=")
    )
    return f"{payload}.{_link_signature(business_id, email)}"


def read_unsubscribe_token(token: str) -> tuple[UUID, str]:
    """The (business id, lowercased email) a token names.

    Raises:
        UnsubscribeLinkError: malformed, or the signature doesn't match.
    """
    try:
        payload, signature = token.split(".", 1)
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode()
        business_part, email = decoded.split(":", 1)
        business_id = UUID(business_part)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise UnsubscribeLinkError("malformed unsubscribe token") from exc
    if not hmac.compare_digest(signature, _link_signature(business_id, email)):
        raise UnsubscribeLinkError("unsubscribe token signature doesn't match")
    return business_id, email


def unsubscribe_url(business_id: UUID, email: str) -> str:
    """The link in an email's footer and List-Unsubscribe header.

    Raises:
        UnsubscribeLinkError: EMAIL_LINK_SECRET or WEBHOOK_URL (the API's public base) is unset.
    """
    if not settings.webhook_url:
        raise UnsubscribeLinkError("WEBHOOK_URL is not set")
    return f"{settings.webhook_url.rstrip('/')}/api/v1/email/unsubscribe?token={unsubscribe_token(business_id, email)}"


async def is_unsubscribed(db: AsyncSession, business_id: UUID, email: str) -> bool:
    """Whether this address is on the business's unsubscribe list."""
    return (
        await db.execute(
            select(EmailUnsubscribe.id).where(
                EmailUnsubscribe.business_id == business_id,
                EmailUnsubscribe.email == email.lower(),
            )
        )
    ).first() is not None


async def record_unsubscribe(db: AsyncSession, business_id: UUID, email: str, reason: str) -> bool:
    """Put an address on the business's unsubscribe list. Idempotent. The caller commits.

    Args:
        db: The session.
        business_id: The business it applies to (each business is its own sender).
        email: The address, any case.
        reason: One of EMAIL_UNSUBSCRIBE_REASONS.

    Returns:
        True when it was newly added, False when it was already there.

    Raises:
        ValueError: an unknown reason (a programming error).
    """
    if reason not in EMAIL_UNSUBSCRIBE_REASONS:
        raise ValueError(f"unknown unsubscribe reason {reason!r}")
    if await is_unsubscribed(db, business_id, email):
        return False
    db.add(EmailUnsubscribe(business_id=business_id, email=email.lower(), reason=reason))
    await db.flush()
    log.info("customer_email.unsubscribed", business_id=str(business_id), reason=reason)
    return True


# ── Sending ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class SendResult:
    """What happened to one send. Only status="sent" means Resend accepted it."""

    status: str  # sent | skipped_not_configured | unsubscribed | error
    id: str | None = None  # Resend's id on success
    error: str | None = None  # a short reason for "error"


async def send_customer_email(
    db: AsyncSession,
    business: Business,
    to: str,
    subject: str,
    text: str,
    *,
    campaign_id: UUID | None = None,
    in_reply_to: str | None = None,
) -> SendResult:
    """Send one plain-text email from the business to a customer. Never raises.

    Campaign emails (`campaign_id` set) are checked against the unsubscribe
    list and carry the List-Unsubscribe headers Gmail and Yahoo require for
    one-click unsubscribe; the caller puts the visible footer in `text`. A
    reply to a customer's own email isn't blocked by the list: they wrote to us.

    Args:
        db: The session (reads the unsubscribe list; may create the reply token).
        business: The sender.
        to: The customer's address.
        subject: Subject line.
        text: Plain-text body.
        campaign_id: The campaign this belongs to, or None for a reply. Sent to
            Resend as a tag so bounce and complaint events can be traced back.
        in_reply_to: The Message-ID being answered, so it threads in their mail app.

    Returns:
        SendResult.
    """
    recipient = to.strip().lower()
    if not customer_email_enabled():
        log.info("customer_email.skipped_not_configured", business_id=str(business.id))
        return SendResult(status="skipped_not_configured")
    headers: dict[str, str] = {}
    if campaign_id is not None:
        if await is_unsubscribed(db, business.id, recipient):
            return SendResult(status="unsubscribed")
        try:
            link = unsubscribe_url(business.id, recipient)
        except UnsubscribeLinkError as exc:
            log.error("customer_email.no_unsubscribe_link", error=str(exc))
            return SendResult(status="error", error=str(exc))
        headers["List-Unsubscribe"] = f"<{link}>"
        headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    if in_reply_to:
        headers["In-Reply-To"] = in_reply_to
        headers["References"] = in_reply_to
    tags = [{"name": "business_id", "value": str(business.id)}]
    if campaign_id is not None:
        tags.append({"name": "campaign_id", "value": str(campaign_id)})
    payload: dict[str, Any] = {
        "from": sender_address(business),
        "to": [recipient],
        "reply_to": reply_address(business),
        "subject": subject,
        "text": text,
        "tags": tags,
    }
    if headers:
        payload["headers"] = headers
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                _RESEND_SEND_URL,
                json=payload,
                headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            )
    except httpx.HTTPError as exc:
        log.warning("customer_email.send_error", business_id=str(business.id), error=str(exc))
        return SendResult(status="error", error=str(exc) or type(exc).__name__)
    if resp.status_code >= 400:
        log.warning(
            "customer_email.send_failed", status_code=resp.status_code, response=resp.text[:500]
        )
        return SendResult(status="error", error=f"Resend {resp.status_code}: {resp.text[:200]}")
    message_id = resp.json().get("id")
    log.info(
        "customer_email.sent",
        business_id=str(business.id),
        id=message_id,
        campaign=bool(campaign_id),
    )
    return SendResult(status="sent", id=message_id)


# ── Webhooks and received email ──────────────────────────────────


def webhook_signature_valid(
    body: bytes, headers: Mapping[str, str], secret: str, now: float | None = None
) -> bool:
    """Whether a Resend webhook is really from Resend: its Svix signature matches and it's recent.

    Resend signs webhooks the Svix way: HMAC-SHA256, keyed with the secret's
    base64 part (after "whsec_"), over "<svix-id>.<svix-timestamp>.<raw body>";
    svix-signature lists one or more "v1,<base64>" signatures. Checked by hand
    rather than adding the svix library.

    Returns:
        True only when every header is there, the timestamp is within 5
        minutes, and one v1 signature matches. Never raises.
    """
    message_id = headers.get("svix-id")
    timestamp = headers.get("svix-timestamp")
    signatures = headers.get("svix-signature")
    if not (message_id and timestamp and signatures):
        return False
    try:
        sent_at = int(timestamp)
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (ValueError, binascii.Error):
        return False
    if abs((time.time() if now is None else now) - sent_at) > _WEBHOOK_TOLERANCE_SECONDS:
        return False
    signed = f"{message_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, sha256).digest()).decode()
    return any(
        hmac.compare_digest(expected, signature.removeprefix("v1,"))
        for signature in signatures.split()
        if signature.startswith("v1,")
    )


class ReceivedEmailError(Exception):
    """Resend couldn't give us a received email; the webhook asks Resend to retry."""


@dataclass(frozen=True)
class ReceivedEmail:
    """One email Resend received at the customer email domain."""

    id: str  # Resend's id; a retried webhook carries the same one
    sender: str  # the From address alone, lowercased
    sender_name: str | None  # the From display name, if any ("Jennie Lee")
    recipients: tuple[str, ...]  # To, Cc and forwarded-for addresses, lowercased
    subject: str
    text: str  # the plain-text body, or the HTML body's text
    message_id: str | None  # the email's Message-ID header, to thread our answer
    # Resend's own checks of the sender: "pass", "fail", ... or "unknown".
    dkim: str
    dmarc: str

    @property
    def proven(self) -> bool:
        """Whether Resend proved it came from its From address (DKIM or DMARC passed)."""
        return "pass" in (self.dkim, self.dmarc)


async def fetch_received_email(email_id: str) -> ReceivedEmail:
    """Fetch one received email from Resend.

    Raises:
        ReceivedEmailError: no key, Resend didn't answer, or answered with an error.
    """
    if not settings.resend_api_key:
        raise ReceivedEmailError("RESEND_API_KEY is not set")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            resp = await client.get(
                _RESEND_RECEIVED_URL.format(email_id=email_id),
                headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            )
    except httpx.HTTPError as exc:
        log.warning("customer_email.fetch_failed", email_id=email_id, error=str(exc))
        raise ReceivedEmailError(str(exc)) from exc
    if resp.status_code >= 400:
        log.warning("customer_email.fetch_failed", email_id=email_id, status_code=resp.status_code)
        raise ReceivedEmailError(f"Resend {resp.status_code}: {resp.text[:200]}")
    try:
        data: dict[str, Any] = resp.json()
    except ValueError as exc:
        raise ReceivedEmailError("Resend answered with something that isn't JSON") from exc
    authentication = data.get("authentication") or {}
    recipients = [
        *(data.get("to") or []),
        *(data.get("cc") or []),
        *(data.get("received_for") or []),
    ]
    raw_from = str(data.get("from") or "")
    headers = data.get("headers") or {}
    message_id = (
        headers.get("message-id") or headers.get("Message-ID")
        if isinstance(headers, dict)
        else None
    )
    return ReceivedEmail(
        id=str(data.get("id") or email_id),
        sender=bare_address(raw_from),
        sender_name=parseaddr(raw_from)[0].strip() or None,
        recipients=tuple(address for raw in recipients if (address := bare_address(str(raw)))),
        subject=str(data.get("subject") or ""),
        text=(data.get("text") or "").strip() or html_to_text(data.get("html") or ""),
        message_id=str(message_id) if message_id else None,
        dkim=str(authentication.get("dkim") or "unknown"),
        dmarc=str(authentication.get("dmarc") or "unknown"),
    )


# Tags that start a new line when an HTML email is read as text.
_BLOCK_TAGS = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table"})
# Tags whose contents are code or styling, never words to read.
_SKIPPED_TAGS = frozenset({"script", "style", "head", "title"})


class _TextCollector(HTMLParser):
    """Collects an HTML email's visible words, one line per block."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []  # text pieces and line breaks, in order
        self.skipping = 0  # how many skipped tags we're inside

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self.skipping += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS and self.skipping:
            self.skipping -= 1

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """The visible text of an HTML email, one line per block, blank lines dropped."""
    collector = _TextCollector()
    collector.feed(html)
    collector.close()
    lines = (" ".join(line.split()) for line in "".join(collector.parts).splitlines())
    return "\n".join(line for line in lines if line)


# Lines that start the quoted earlier message in a reply ("On Mon, ... wrote:",
# "-----Original Message-----", Outlook's "From: ..." block).
_QUOTE_START_RE = re.compile(
    r"^(on .{3,200} wrote:|-{2,}\s*original message\s*-{2,}|from:\s.+|sent from my \w+)",
    re.IGNORECASE,
)


def strip_quoted_reply(text: str) -> str:
    """The new part of a reply: everything before the quoted earlier message.

    Mail apps append the message being answered; the AI should read only what
    the customer just wrote. Lines starting with ">" are dropped too.
    """
    kept: list[str] = []
    for line in text.splitlines():
        if _QUOTE_START_RE.match(line.strip()):
            break
        if line.lstrip().startswith(">"):
            continue
        kept.append(line)
    return "\n".join(kept).strip() or text.strip()
