"""Inbound SMS webhook — Twilio posts incoming texts here.

Scope for this slice is A2P compliance only: honor STOP / HELP / START keywords
so we never text a number that has opted out. Conversational SMS intake is a
separate, larger feature and is intentionally not handled here.

Because all pilots send from one shared Avansa number, an opt-out applies to
every customer record matching that phone — if they said STOP to our number, we
stop texting them from it.

Twilio sends application/x-www-form-urlencoded with From / To / Body. We reply
with TwiML so the carrier delivers a confirmation for STOP/HELP.
"""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends, Form, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models import Customer
from app.services.sms import normalize_e164

log = structlog.get_logger()
router = APIRouter()

# Carrier-standard opt-out / opt-in / help keywords (case-insensitive).
_STOP_KEYWORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}
_START_KEYWORDS = {"start", "yes", "unstop"}
_HELP_KEYWORDS = {"help", "info"}


def _twiml(message: str | None) -> Response:
    """Return a TwiML response — with a reply <Message> or an empty ack."""
    body = f"<Response><Message>{message}</Message></Response>" if message else "<Response></Response>"
    return Response(content=body, media_type="application/xml")


async def _set_opt_out(db: AsyncSession, phone: str, opted_out: bool) -> int:
    """Flag every Customer matching `phone` as opted in/out of SMS.

    Phones are stored in whatever format the caller gave, so we pre-filter on the
    last 4 digits (contiguous even in formatted numbers) and confirm a full
    normalized match in Python. Returns the number of rows updated.
    """
    normalized = normalize_e164(phone)
    if normalized is None:
        return 0
    last4 = normalized[-4:]
    result = await db.execute(select(Customer).where(Customer.phone.ilike(f"%{last4}%")))
    updated = 0
    for customer in result.scalars().all():
        if normalize_e164(customer.phone or "") != normalized:
            continue
        prefs = dict(customer.preferences_json or {})
        if opted_out:
            prefs["sms_opt_out"] = True
        else:
            prefs.pop("sms_opt_out", None)
        customer.preferences_json = prefs
        updated += 1
    await db.flush()
    return updated


@router.post("/inbound")
async def inbound_sms(
    # Twilio posts the capitalized field names From / Body; map them to
    # lint-friendly lowercase params via aliases.
    from_number: str = Form(default="", alias="From"),
    body: str = Form(default="", alias="Body"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Handle inbound SMS — STOP/START/HELP keywords only (A2P compliance)."""
    keyword = body.strip().lower()
    log.info("sms.inbound", from_=from_number, keyword=keyword[:32])

    if keyword in _STOP_KEYWORDS:
        count = await _set_opt_out(db, from_number, opted_out=True)
        log.info("sms.opt_out", from_=from_number, customers_updated=count)
        return _twiml("You're unsubscribed and won't receive more texts. Reply START to opt back in.")

    if keyword in _START_KEYWORDS:
        count = await _set_opt_out(db, from_number, opted_out=False)
        log.info("sms.opt_in", from_=from_number, customers_updated=count)
        return _twiml("You're opted back in. Reply STOP to unsubscribe at any time.")

    if keyword in _HELP_KEYWORDS:
        return _twiml("Avansa booking assistant. Reply STOP to unsubscribe. Msg & data rates may apply.")

    # Anything else: ack with no reply (conversational SMS is out of scope here).
    return _twiml(None)
