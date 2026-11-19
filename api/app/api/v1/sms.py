"""Twilio SMS webhooks: inbound texts and outbound delivery-status callbacks.

`/inbound` scope is A2P compliance: honor STOP / HELP / START keywords so
we never text a number that has opted out. One extra: a team member who
texts "1" back to a live-transfer heads-up is told to press 1 on the call.
Conversational SMS intake is a separate, larger feature and is
intentionally not handled here.

Opt-outs are recorded in `sms_opt_outs` against the pair of numbers involved —
the customer's number and the Avansa number they texted (Twilio's `To`) — which
is the pair US carriers enforce on. While all pilots share one Avansa number
that means a STOP stops us texting that person entirely; once businesses have
their own numbers, the same code scopes the opt-out to the number they texted.

Twilio sends application/x-www-form-urlencoded with From / To / Body. We reply
with TwiML so the carrier delivers a confirmation for STOP/HELP.

`/status` is the StatusCallback every send registers (app.services.sms.send_sms)
when WEBHOOK_URL is set — it's how we learn a message Twilio *accepted* later
came back delivered/undelivered/failed, updating the owner-alert trace that
`app.services.owner_notifications` recorded at send time.

Every request here is validated against Twilio's `X-Twilio-Signature` (see
`_verify_twilio_signature`) — without it, anyone who finds these URLs could
forge a STOP (silently killing a customer's texts), a START (re-subscribing an
opted-out number, a carrier-compliance problem), or a fake delivery status.
"""

from __future__ import annotations

import base64
import hmac
from collections.abc import Mapping
from hashlib import sha1

import structlog
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.services.alert_recipients import is_alert_recipient, record_consent_reply
from app.services.owner_notifications import record_delivery_status
from app.services.sms import clear_opt_out, record_opt_out

log = structlog.get_logger()
router = APIRouter()

# Carrier-standard opt-out / opt-in / help keywords (case-insensitive).
# Reply to a team member who texts "1" after a live-transfer heads-up.
_TEXTED_1_REPLY = (
    "Texting 1 doesn't connect you. To take a live transfer, answer the phone call "
    "from your Avansa number and press 1 during the call."
)
_STOP_KEYWORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}
_START_KEYWORDS = {"start", "yes", "unstop"}
_HELP_KEYWORDS = {"help", "info"}


def _verify_twilio_signature(
    url: str,
    params: Mapping[str, str],
    signature_header: str | None,
) -> bool:
    """Return True if a Twilio webhook request is authenticated (or we're in dev).

    Twilio's algorithm (https://www.twilio.com/docs/usage/webhooks/webhooks-security):
    take the full URL Twilio requested, append every POST param's key
    immediately followed by its value, sorted by key, then base64-encode the
    HMAC-SHA1 of that string keyed on the account auth token. `url` must be the
    public URL Twilio actually signed (settings.webhook_url + path), not
    whatever internal/proxied URL FastAPI sees, or every request fails behind
    a reverse proxy.

    Dev mode short-circuits, matching `_verify_vapi_signature`'s convention.
    """
    if settings.env == "dev":
        return True
    if not settings.twilio_auth_token:
        # No token configured ⇒ nothing to validate against; reject rather
        # than silently accept.
        return False
    if not signature_header:
        return False

    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(settings.twilio_auth_token.encode(), data.encode("utf-8"), sha1).digest()
    expected = base64.b64encode(digest).decode()
    return hmac.compare_digest(expected, signature_header)


def _public_url(request: Request) -> str:
    """Reconstruct the URL Twilio signed: our public webhook_url + this path."""
    url = f"{settings.webhook_url}{request.url.path}"
    if request.url.query:
        url += f"?{request.url.query}"
    return url


def _twiml(message: str | None) -> Response:
    """Return a TwiML response — with a reply <Message> or an empty ack."""
    body = (
        f"<Response><Message>{message}</Message></Response>" if message else "<Response></Response>"
    )
    return Response(content=body, media_type="application/xml")


@router.post("/inbound")
async def inbound_sms(
    request: Request,
    # Twilio posts the capitalized field names From / To / Body; map them to
    # lint-friendly lowercase params via aliases. `to_number` is the Avansa
    # number that was texted — the second half of the opt-out key.
    from_number: str = Form(default="", alias="From"),
    to_number: str = Form(default="", alias="To"),
    body: str = Form(default="", alias="Body"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Handle inbound SMS: STOP/START/HELP keywords (A2P compliance), plus a team member's texted "1"."""
    # Signature covers every field Twilio sent, not just the three we read
    # above, so pull the full form rather than reusing the typed params.
    form_params = {key: str(value) for key, value in (await request.form()).items()}
    signature = request.headers.get("X-Twilio-Signature")
    if not _verify_twilio_signature(_public_url(request), form_params, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    keyword = body.strip().lower()
    log.info("sms.inbound", from_=from_number, to=to_number, keyword=keyword[:32])

    if keyword in _STOP_KEYWORDS:
        created = await record_opt_out(db, from_number, to_number)
        # A person on an alert list who texts STOP stops getting alerts, and
        # Settings shows them as opted out.
        await record_consent_reply(db, from_number, granted=False)
        log.info("sms.opt_out", from_=from_number, to=to_number, created=created)
        return _twiml(
            "You're unsubscribed and won't receive more texts. Reply START to opt back in."
        )

    if keyword in _START_KEYWORDS:
        cleared = await clear_opt_out(db, from_number, to_number)
        # YES is also the answer to "Reply YES to get alerts": the person on
        # an alert list agrees to alert texts from every business that listed them.
        joined = await record_consent_reply(db, from_number, granted=True)
        log.info(
            "sms.opt_in", from_=from_number, to=to_number, cleared=cleared, alert_lists=len(joined)
        )
        if joined:
            return _twiml(
                f"Thanks! You'll now get customer alerts for {', '.join(joined)}. "
                "Reply STOP to opt out."
            )
        return _twiml("You're opted back in. Reply STOP to unsubscribe at any time.")

    if keyword in _HELP_KEYWORDS:
        return _twiml(
            "Avansa booking assistant. Reply STOP to unsubscribe. Msg & data rates may apply."
        )

    if keyword == "1" and await is_alert_recipient(db, from_number):
        # The live-transfer heads-up says "press 1 on the call"; someone who
        # texts 1 back instead would otherwise hear nothing and miss the call.
        return _twiml(_TEXTED_1_REPLY)

    # Anything else: ack with no reply (conversational SMS is out of scope here).
    return _twiml(None)


@router.post("/status", status_code=status.HTTP_204_NO_CONTENT)
async def sms_status(
    request: Request,
    message_sid: str = Form(default="", alias="MessageSid"),
    message_status: str = Form(default="", alias="MessageStatus"),
    error_code: str | None = Form(default=None, alias="ErrorCode"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Twilio's delivery-status callback — updates an owner alert's trace.

    Registered as every send's StatusCallback (see app.services.sms.send_sms).
    Most callbacks are for sends we don't track (customer-facing SMS has no
    SmsDeliveryReceipt row) and just no-op; only owner alerts have a matching
    row. Always 204 regardless of outcome — Twilio doesn't read the body, and
    a non-2xx would make it retry a callback we're never going to match.
    """
    form_params = {key: str(value) for key, value in (await request.form()).items()}
    signature = request.headers.get("X-Twilio-Signature")
    if not _verify_twilio_signature(_public_url(request), form_params, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    matched = await record_delivery_status(db, message_sid, message_status, error_code)
    log.info(
        "sms.delivery_status",
        sid=message_sid,
        delivery_status=message_status,
        error_code=error_code,
        matched=matched,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
