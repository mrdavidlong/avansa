"""Inbound SMS webhook — Twilio posts incoming texts here.

Scope for this slice is A2P compliance only: honor STOP / HELP / START keywords
so we never text a number that has opted out. Conversational SMS intake is a
separate, larger feature and is intentionally not handled here.

Opt-outs are recorded in `sms_opt_outs` against the pair of numbers involved —
the customer's number and the Avansa number they texted (Twilio's `To`) — which
is the pair US carriers enforce on. While all pilots share one Avansa number
that means a STOP stops us texting that person entirely; once businesses have
their own numbers, the same code scopes the opt-out to the number they texted.

Twilio sends application/x-www-form-urlencoded with From / To / Body. We reply
with TwiML so the carrier delivers a confirmation for STOP/HELP.
"""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends, Form, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.services.sms import clear_opt_out, record_opt_out

log = structlog.get_logger()
router = APIRouter()

# Carrier-standard opt-out / opt-in / help keywords (case-insensitive).
_STOP_KEYWORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}
_START_KEYWORDS = {"start", "yes", "unstop"}
_HELP_KEYWORDS = {"help", "info"}


def _twiml(message: str | None) -> Response:
    """Return a TwiML response — with a reply <Message> or an empty ack."""
    body = (
        f"<Response><Message>{message}</Message></Response>" if message else "<Response></Response>"
    )
    return Response(content=body, media_type="application/xml")


@router.post("/inbound")
async def inbound_sms(
    # Twilio posts the capitalized field names From / To / Body; map them to
    # lint-friendly lowercase params via aliases. `to_number` is the Avansa
    # number that was texted — the second half of the opt-out key.
    from_number: str = Form(default="", alias="From"),
    to_number: str = Form(default="", alias="To"),
    body: str = Form(default="", alias="Body"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Handle inbound SMS — STOP/START/HELP keywords only (A2P compliance)."""
    keyword = body.strip().lower()
    log.info("sms.inbound", from_=from_number, to=to_number, keyword=keyword[:32])

    if keyword in _STOP_KEYWORDS:
        created = await record_opt_out(db, from_number, to_number)
        log.info("sms.opt_out", from_=from_number, to=to_number, created=created)
        return _twiml(
            "You're unsubscribed and won't receive more texts. Reply START to opt back in."
        )

    if keyword in _START_KEYWORDS:
        cleared = await clear_opt_out(db, from_number, to_number)
        log.info("sms.opt_in", from_=from_number, to=to_number, cleared=cleared)
        return _twiml("You're opted back in. Reply STOP to unsubscribe at any time.")

    if keyword in _HELP_KEYWORDS:
        return _twiml(
            "Avansa booking assistant. Reply STOP to unsubscribe. Msg & data rates may apply."
        )

    # Anything else: ack with no reply (conversational SMS is out of scope here).
    return _twiml(None)
