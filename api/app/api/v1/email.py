"""Customer email endpoints (Contacts M5).

- GET  /email/unsubscribe?token=   the footer link: a page with one button
- POST /email/unsubscribe?token=   that button, and mail apps' one-click
  unsubscribe (RFC 8058 List-Unsubscribe-Post): puts the address on the list
- POST /email/inbound              Resend: a customer's reply arrived
- POST /email/events               Resend: a bounce or spam complaint
- POST /email/conversations/{id}/send-draft      owner sends the AI's (edited) answer
- POST /email/conversations/{id}/discard-draft   owner throws the draft away
- GET/PUT /email/settings          whether the AI's email answers wait for approval

The unsubscribe and webhook endpoints are public (no sign-in): the token or
the Svix signature is the proof. Webhooks answer 503 until their secret is
set, in every environment, so nobody can post fake events.
"""

from __future__ import annotations

import html
import json
from typing import Any
from uuid import UUID

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.auth import AuthUser, get_current_user, require_owner
from app.core.config import settings
from app.core.database import get_db
from app.models import Business, Conversation
from app.services.campaigns import record_campaign_event
from app.services.customer_email import (
    ReceivedEmailError,
    UnsubscribeLinkError,
    bare_address,
    fetch_received_email,
    read_unsubscribe_token,
    record_unsubscribe,
    webhook_signature_valid,
)
from app.services.email_inbound import (
    EMAIL_APPROVAL_KEY,
    EMAIL_STATE_KEY,
    email_replies_need_approval,
    handle_received_email,
    send_draft,
    set_email_state,
)

log = structlog.get_logger()

router = APIRouter()

# Resend event types that mean "never email this address again".
_UNSUBSCRIBING_EVENTS: dict[str, str] = {"email.bounced": "bounce", "email.complained": "complaint"}


def _page(title: str, body_html: str) -> HTMLResponse:
    """A small standalone page (the unsubscribe flow runs outside the dashboard)."""
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;"
        "color:#0f172a}button{background:#0f172a;color:#fff;border:0;border-radius:6px;"
        "padding:.6rem 1rem;font-size:1rem;cursor:pointer}</style></head>"
        f"<body>{body_html}</body></html>"
    )


async def _read_token(db: AsyncSession, token: str) -> tuple[Business, str]:
    try:
        business_id, email = read_unsubscribe_token(token)
    except UnsubscribeLinkError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="This link has expired."
        ) from exc
    business = await db.get(Business, business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This link has expired.")
    return business, email


@router.get("/unsubscribe", response_class=HTMLResponse)
async def unsubscribe_page(token: str, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    """The footer link. Shows a button rather than unsubscribing on load: link
    checkers in mail apps open links, and that mustn't unsubscribe anyone."""
    business, email = await _read_token(db, token)
    name = html.escape(business.name)
    return _page(
        f"Unsubscribe from {business.name}",
        f"<h1>Stop emails from {name}?</h1><p>{html.escape(email)} won't get offers or "
        f"reminders from {name} by email any more.</p>"
        f"<form method='post'><button type='submit'>Unsubscribe</button></form>",
    )


@router.post("/unsubscribe", response_class=HTMLResponse)
async def unsubscribe(token: str, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    """Put the address on the business's unsubscribe list. Idempotent.

    Also the target of the List-Unsubscribe-Post one-click button in Gmail
    and Yahoo, which POSTs "List-Unsubscribe=One-Click"; the body is ignored.
    """
    business, email = await _read_token(db, token)
    await record_unsubscribe(db, business.id, email, "link")
    return _page(
        "Unsubscribed",
        f"<h1>You're unsubscribed</h1><p>{html.escape(business.name)} won't email "
        f"{html.escape(email)} offers or reminders again.</p>",
    )


async def _verified_event(request: Request, secret: str | None) -> dict[str, Any]:
    """The webhook's JSON after checking it's really from Resend.

    Raises:
        HTTPException 503: the webhook's secret isn't set.
        HTTPException 403: bad or old signature.
        HTTPException 400: not a JSON object.
    """
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer email isn't set up"
        )
    body = await request.body()
    if not webhook_signature_valid(body, request.headers, secret):
        log.warning("customer_email.webhook_bad_signature", path=request.url.path)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid signature")
    try:
        event = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Not JSON") from exc
    if not isinstance(event, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Not a JSON object")
    return event


@router.post("/inbound")
async def email_inbound(request: Request, background: BackgroundTasks) -> dict[str, bool]:
    """Resend's `email.received` webhook: fetch the email, then handle it in the background.

    The fetch happens while Resend waits, so a failure asks Resend to retry
    (502) instead of losing the email. Handling (the AI's answer) runs after
    we've answered, so Resend doesn't time out.
    """
    event = await _verified_event(request, settings.resend_inbound_webhook_secret)
    if event.get("type") != "email.received":
        return {"ok": True}
    data = event.get("data") or {}
    email_id = data.get("email_id") if isinstance(data, dict) else None
    if not email_id:
        return {"ok": True}
    try:
        received = await fetch_received_email(str(email_id))
    except ReceivedEmailError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Couldn't fetch the email"
        ) from exc
    background.add_task(handle_received_email, received)
    return {"ok": True}


def _event_tag(data: dict[str, Any], name: str) -> str | None:
    """A tag we sent with the email, as Resend echoes it (a dict, or a list of name/value pairs)."""
    tags = data.get("tags")
    if isinstance(tags, dict):
        value = tags.get(name)
        return str(value) if value else None
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, dict) and tag.get("name") == name and tag.get("value"):
                return str(tag["value"])
    return None


@router.post("/events")
async def email_events(request: Request, db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    """Resend's delivery events: a bounce or a spam complaint puts the address on
    the sending business's unsubscribe list. Other events are acknowledged and ignored."""
    event = await _verified_event(request, settings.resend_events_webhook_secret)
    reason = _UNSUBSCRIBING_EVENTS.get(str(event.get("type")))
    data = event.get("data")
    if reason is None or not isinstance(data, dict):
        return {"ok": True}
    business_id_raw = _event_tag(data, "business_id")
    try:
        business_id = UUID(business_id_raw) if business_id_raw else None
    except ValueError:
        business_id = None
    if business_id is None or await db.get(Business, business_id) is None:
        log.warning("customer_email.event_without_business", type=event.get("type"))
        return {"ok": True}
    recipients = data.get("to") or []
    for raw in recipients if isinstance(recipients, list) else [recipients]:
        address = bare_address(str(raw))
        if address:
            await record_unsubscribe(db, business_id, address, reason)
    # Count it against its campaign; too many complaints pause the business's campaigns.
    campaign_id_raw = _event_tag(data, "campaign_id")
    if campaign_id_raw:
        try:
            campaign_id = UUID(campaign_id_raw)
        except ValueError:
            campaign_id = None
        business = await db.get(Business, business_id)
        if campaign_id is not None and business is not None:
            await record_campaign_event(db, business, campaign_id, reason)
    return {"ok": True}


class SendDraftRequest(BaseModel):
    """The answer to send: the AI's draft as is, or the owner's edit of it."""

    body: str = Field(min_length=1, max_length=20_000)


async def _owned_email_conversation(
    db: AsyncSession, user: AuthUser, conversation_id: UUID
) -> Conversation:
    conversation = await db.get(Conversation, conversation_id)
    if (
        conversation is None
        or conversation.business_id != user.business_id
        or conversation.channel != "email"
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Email conversation not found"
        )
    return conversation


@router.post("/conversations/{conversation_id}/send-draft")
async def send_email_draft(
    conversation_id: UUID,
    payload: SendDraftRequest,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Send the answer on an email conversation. Any team member can.

    Raises:
        HTTPException 404: not this business's email conversation.
        HTTPException 409: email isn't set up, or the send failed (the draft is kept).
    """
    conversation = await _owned_email_conversation(db, user, conversation_id)
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    outcome = await send_draft(db, business, conversation, payload.body, sender_name=user.email)
    if outcome != "sent":
        detail = {
            "skipped_not_configured": "Customer email isn't set up yet.",
            "no_address": "There's no email address to reply to.",
        }.get(outcome, "The email didn't go out. Try again.")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    return {"status": "sent"}


@router.post("/conversations/{conversation_id}/discard-draft")
async def discard_email_draft(
    conversation_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Throw away the AI's draft without sending anything."""
    conversation = await _owned_email_conversation(db, user, conversation_id)
    if (conversation.state_json or {}).get(EMAIL_STATE_KEY):
        set_email_state(conversation, draft=None, draft_created_at=None, send_error=None)
        await db.flush()
    return {"status": "discarded"}


class EmailSettings(BaseModel):
    """The business's customer-email settings."""

    replies_need_approval: bool  # the AI's email answers wait for a team member to send them


@router.get("/settings", response_model=EmailSettings)
async def get_email_settings(
    user: AuthUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> EmailSettings:
    """Whether the AI's email answers wait for approval (on by default)."""
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    return EmailSettings(replies_need_approval=email_replies_need_approval(business))


@router.put("/settings", response_model=EmailSettings)
async def update_email_settings(
    payload: EmailSettings,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> EmailSettings:
    """Turn approval of the AI's email answers on or off. Owner only.

    Its own endpoint so it can't overwrite the rest of settings_json.
    """
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    settings_json = dict(business.settings_json or {})
    settings_json[EMAIL_APPROVAL_KEY] = payload.replies_need_approval
    business.settings_json = settings_json
    flag_modified(business, "settings_json")
    await db.flush()
    return EmailSettings(replies_need_approval=payload.replies_need_approval)
