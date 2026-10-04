"""Webhooks for the restaurant booking demo, mounted at /demo.

- POST /demo/sms: Twilio inbound-SMS webhook for the demo. Replies inline with TwiML.
- POST /demo/vapi/events: Vapi server messages for demo calls (end-of-call report).

Unlike the production /api/v1/sms webhooks, the Twilio signature check here is
enforced even in dev. This endpoint runs behind a public ngrok URL and places
real phone calls, so an unsigned request must never get through.
"""

from __future__ import annotations

import base64
import hmac
from hashlib import sha1
from xml.sax.saxutils import escape

import structlog
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response, status

from app.core.config import settings
from app.demo import restaurant_booking as booking
from app.services.sms import normalize_e164

log = structlog.get_logger()
router = APIRouter()


def twilio_signature_valid(url: str, params: dict[str, str], signature: str | None) -> bool:
    """Check Twilio's X-Twilio-Signature (HMAC-SHA1 of URL + sorted params)."""
    if not settings.twilio_auth_token or not signature:
        return False
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(settings.twilio_auth_token.encode(), data.encode("utf-8"), sha1).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature)


def _twiml(message: str) -> Response:
    body = f"<Response><Message>{escape(message)}</Message></Response>"
    return Response(content=body, media_type="application/xml")


@router.post("/sms")
async def demo_inbound_sms(request: Request, background: BackgroundTasks) -> Response:
    """Advance the sender's booking conversation and reply with the next question."""
    params = {key: str(value) for key, value in (await request.form()).items()}
    signed_url = f"{settings.public_base_url}/demo/sms"
    if not twilio_signature_valid(signed_url, params, request.headers.get("X-Twilio-Signature")):
        log.warning("demo.sms_bad_signature", url=signed_url)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid signature")

    sender = normalize_e164(params.get("From", ""))
    if sender is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing From")

    try:
        reply, start_call = await booking.handle_inbound_sms(sender, params.get("Body", ""))
    except Exception as exc:
        log.error("demo.sms_turn_failed", sender=sender, error=str(exc))
        return _twiml("Sorry, something went wrong on my end. Text 'reset' to start over.")
    if start_call:
        background.add_task(booking.start_booking_call, sender)
    return _twiml(reply)


@router.post("/vapi/events")
async def demo_vapi_events(request: Request, background: BackgroundTasks) -> dict[str, bool]:
    """Receive Vapi server messages for demo calls; act on the end-of-call report."""
    if settings.vapi_webhook_secret:
        provided = request.headers.get("X-Vapi-Secret") or ""
        if not hmac.compare_digest(provided, settings.vapi_webhook_secret):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid secret")

    message = (await request.json()).get("message") or {}
    kind = message.get("type")
    call_id = (message.get("call") or {}).get("id", "")
    if kind == "status-update":
        log.info("demo.call_status", call_id=call_id, status=message.get("status"))
    elif kind == "end-of-call-report":
        transcript = (message.get("artifact") or {}).get("transcript") or message.get(
            "transcript", ""
        )
        log.info(
            "demo.call_ended",
            call_id=call_id,
            ended_reason=message.get("endedReason"),
            transcript_chars=len(transcript),
        )
        # Return 200 to Vapi immediately; Claude + SMS run after the response.
        background.add_task(booking.handle_call_ended, call_id, transcript)
    return {"ok": True}
