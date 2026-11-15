"""Google Calendar OAuth integration endpoints and push-notification webhook.

Avansa ↔ Google Calendar sync — two directions:

  Avansa → GCal (V1, always on):
    create_booking  → events().insert()
    reschedule      → events().patch()
    cancel          → events().delete()
    Handled by GoogleCalendarAdapter (api/app/adapters/booking/google_calendar.py).

  GCal → Avansa (V1.5, requires WEBHOOK_URL to be publicly reachable):
    On OAuth connect → subscribe to GCal push notifications via events().watch().
    Google POSTs to /api/v1/integrations/google/calendar-webhook on any change.
    Handler fetches changed events, matches by external_booking_id, and updates
    Avansa bookings. Writes directly to DB — never re-pushes to GCal to avoid loops.
    Subscription auto-renews inside the webhook handler when expiry is < 2 days away.

Endpoint index:
  1. GET  /integrations/google/auth-url          → OAuth consent URL
  2. GET  /integrations/google/callback          → verify signed state, exchange code, save tokens, subscribe
  3. GET  /integrations                          → list active integrations
  4. DELETE /integrations/google                 → disconnect; re-label upcoming bookings
  5. POST /integrations/google/calendar-webhook  → inbound GCal push notifications (unauthed)
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.booking.google_calendar import _build_service
from app.core.auth import AuthUser, get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models import Booking, Integration
from app.schemas import IntegrationOut

log = logging.getLogger(__name__)
router = APIRouter()

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
_GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
# RFC 7009 token revocation endpoint. Per Google's docs, POSTing the
# refresh_token here also invalidates every access_token derived from it,
# which is exactly the "disconnect = full revocation" guarantee that
# Google API Services Limited Use Policy requires for our OAuth verification.
_GOOGLE_REVOKE_URI = "https://oauth2.googleapis.com/revoke"


def _frontend_settings_url() -> str:
    """Settings page on whichever frontend origin this deploy is paired with.

    Resolved at call time rather than import time so that overriding
    `frontend_base_url` in tests via Settings() takes effect without a reload.
    """
    return f"{settings.frontend_base_url.rstrip('/')}/settings?tab=availability"

# GCal subscriptions expire after at most 7 days. We renew when < 2 days remain
# so there's always a comfortable overlap window with no missed notifications.
_RENEW_BEFORE_SECONDS = 2 * 24 * 3600  # 2 days



def watch_needs_renewal(push_config: dict[str, Any] | None, now: datetime) -> bool:
    """Whether a Google Calendar watch should be renewed now.

    Args:
        push_config: The integration's `push_config_json` (None if it was
            never subscribed); `expiry_ms` is Google's end time for the
            watch, in epoch milliseconds.
        now: The current time, timezone-aware.

    Returns:
        True when there's no watch, its end time is unknown, or it ends in
        less than `_RENEW_BEFORE_SECONDS` (already-ended watches included).
    """
    expiry_ms = (push_config or {}).get("expiry_ms") or 0
    if not expiry_ms:
        return True
    expiry = datetime.fromtimestamp(int(expiry_ms) / 1000, tz=timezone.utc)
    return (expiry - now).total_seconds() < _RENEW_BEFORE_SECONDS

# How long a consent URL from /google/auth-url stays usable. Long enough to sign
# in to Google and click through consent; short enough that a leaked or stale
# URL is soon worthless.
_STATE_TTL_SECONDS = 10 * 60
# Prefix mixed into every state signature so this HMAC can never be confused
# with some other value signed by the same key.
_STATE_SIGNING_CONTEXT = b"avansa-gcal-oauth-state:"


def _state_signature(payload: str) -> str:
    """HMAC-SHA256 of `payload`, hex-encoded, keyed by the Google client secret.

    The client secret is already a server-only secret that must be set before
    Google Calendar works at all (`_require_google_config`), so no extra env
    var is needed. Rotating it just invalidates consent URLs in flight.
    """
    key = (settings.google_client_secret or "").encode()
    return hmac.new(key, _STATE_SIGNING_CONTEXT + payload.encode(), hashlib.sha256).hexdigest()


def _sign_oauth_state(business_id: UUID, now: float | None = None) -> str:
    """Build the OAuth `state` for a Connect click: `<business_id>.<expiry>.<sig>`.

    Why: Google hands `state` back to our callback untouched, and the callback
    has no dashboard login to check (it's a plain browser redirect from
    Google). Signing it means only this server can say which business a new
    Google connection belongs to, so nobody can attach their own Google
    account to another business by putting that business's ID in `state`.

    Args:
        business_id: the signed-in user's business, from /google/auth-url.
        now: Unix time in seconds; tests pass it to control expiry.

    Returns:
        The state string. Expires `_STATE_TTL_SECONDS` after `now`.
    """
    issued_at = time.time() if now is None else now
    payload = f"{business_id}.{int(issued_at) + _STATE_TTL_SECONDS}"
    return f"{payload}.{_state_signature(payload)}"


def _verify_oauth_state(state: str, now: float | None = None) -> UUID:
    """Check a `state` from Google's callback and return its business ID.

    Args:
        state: the value Google passed back, issued by `_sign_oauth_state`.
        now: Unix time in seconds; tests pass it to control expiry.

    Returns:
        The business ID the state was issued for.

    Raises:
        HTTPException 400 if the state is malformed, its signature doesn't
        match (forged or tampered), or it has expired. The caller must not
        contact Google or write anything in that case.
    """
    invalid = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invalid or expired connection link. Please click Connect Google Calendar again.",
    )
    parts = state.split(".")
    if len(parts) != 3:
        raise invalid
    business_part, expiry_part, signature = parts
    expected = _state_signature(f"{business_part}.{expiry_part}")
    # Constant-time compare so the signature can't be guessed byte by byte.
    if not hmac.compare_digest(signature, expected):
        raise invalid
    try:
        business_id = UUID(business_part)
        expires_at = int(expiry_part)
    except ValueError:
        raise invalid from None
    if (time.time() if now is None else now) > expires_at:
        raise invalid
    return business_id


def _require_google_config() -> None:
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google Calendar integration is not configured on this server.",
        )


# ── List integrations ────────────────────────────────────────────


@router.get("", response_model=list[IntegrationOut])
async def list_integrations(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[Integration]:
    rows = await db.scalars(
        select(Integration).where(Integration.business_id == user.business_id)
    )
    return list(rows)


# ── Connect: get auth URL ────────────────────────────────────────


@router.get("/google/auth-url")
async def google_auth_url(
    user: AuthUser = Depends(get_current_user),
) -> dict[str, str]:
    _require_google_config()
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        # Signed so the callback can trust which business this is for.
        "state": _sign_oauth_state(user.business_id),
    }
    return {"url": f"{_GOOGLE_AUTH_URI}?{urllib.parse.urlencode(params)}"}


# ── Connect: OAuth callback ──────────────────────────────────────


@router.get("/google/callback")
async def google_callback(
    code: str = Query(...),
    state: str = Query(...),  # signed by _sign_oauth_state in /google/auth-url
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    _require_google_config()

    # Verify before anything else: an unverified state must never reach
    # Google's token endpoint or write an Integration row.
    try:
        business_id = _verify_oauth_state(state)
    except HTTPException:
        log.warning("gcal.oauth_callback.rejected_state")
        raise

    async with httpx.AsyncClient() as client:
        token_resp = await client.post(
            _GOOGLE_TOKEN_URI,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
        )

    if token_resp.status_code != 200:
        log.error("Google OAuth token exchange failed: %s", token_resp.text)
        raise HTTPException(status_code=400, detail="Failed to exchange OAuth code.")

    token_data = token_resp.json()
    expiry: datetime | None = None
    if "expires_in" in token_data:
        expiry = datetime.now(timezone.utc) + timedelta(seconds=int(token_data["expires_in"]))

    access_token: str = token_data["access_token"]
    refresh_token: str | None = token_data.get("refresh_token")

    existing = await db.scalar(
        select(Integration).where(
            Integration.business_id == business_id,
            Integration.provider == "google_calendar",
        )
    )

    if existing:
        existing.access_token = access_token
        existing.refresh_token = refresh_token or existing.refresh_token
        existing.token_expiry = expiry
        integration = existing
    else:
        integration = Integration(
            business_id=business_id,
            provider="google_calendar",
            access_token=access_token,
            refresh_token=refresh_token,
            token_expiry=expiry,
        )
        db.add(integration)

    await db.flush()

    # Subscribe to GCal push notifications so GCal edits flow back to Avansa.
    # Skipped silently if WEBHOOK_URL is not configured (e.g. unit tests, no ngrok).
    if settings.webhook_url:
        await _subscribe_gcal_push(integration)
    else:
        log.info(
            "gcal.push_subscription.skipped: WEBHOOK_URL not set — "
            "GCal → Avansa reverse sync will not be active"
        )

    await db.commit()
    return RedirectResponse(url=f"{_frontend_settings_url()}&connected=1")


# ── Disconnect ───────────────────────────────────────────────────


@router.delete("/google", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_google(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    integration = await db.scalar(
        select(Integration).where(
            Integration.business_id == user.business_id,
            Integration.provider == "google_calendar",
        )
    )
    if integration is None:
        raise HTTPException(status_code=404, detail="Google Calendar is not connected.")

    # Revoke the OAuth grant at Google so Avansa stops appearing in the user's
    # myaccount.google.com/permissions list. This is required by Google API
    # Services User Data Policy (Limited Use Disclosure) — the customer's
    # "Disconnect" click in the dashboard MUST translate to a real revocation
    # at Google, not just a local row delete. Best-effort: if Google is
    # unreachable or the token is already invalid we still finish the local
    # disconnect (the customer gave the instruction, so the integration must
    # go even if we can't notify the upstream).
    await _revoke_google_oauth(integration)

    # Stop the push-notification subscription so Google stops sending webhooks.
    if integration.push_config_json:
        _stop_gcal_push(integration)

    # Re-label upcoming google_calendar bookings back to native so they remain
    # visible in Avansa but are no longer managed via Google Calendar.
    now = datetime.now(timezone.utc)
    await db.execute(
        update(Booking)
        .where(
            Booking.business_id == user.business_id,
            Booking.external_system == "google_calendar",
            Booking.end_time > now,
        )
        .values(
            external_system="native",
            sync_status="synced",
            external_booking_id=None,
        )
    )

    await db.delete(integration)
    await db.commit()


# ── (Re-)subscribe to GCal push notifications ───────────────────
# Useful when the integration already exists (e.g. connected before this feature
# shipped) or when a subscription needs to be force-renewed without waiting for
# the auto-renew inside the webhook handler.


@router.post("/google/subscribe", status_code=status.HTTP_200_OK)
async def google_subscribe(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Register (or re-register) a GCal push-notification subscription.

    Call this once after connecting Google Calendar if the integration was
    created before push notifications were enabled. Subsequent subscriptions
    are managed automatically by the webhook handler.
    """
    if not settings.webhook_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WEBHOOK_URL is not configured — GCal push notifications require a public URL.",
        )

    integration = await db.scalar(
        select(Integration).where(
            Integration.business_id == user.business_id,
            Integration.provider == "google_calendar",
        )
    )
    if integration is None:
        raise HTTPException(status_code=404, detail="Google Calendar is not connected.")

    await _subscribe_gcal_push(integration)
    # Push the updated push_config_json; get_db auto-commits after this returns.
    await db.flush()

    cfg = integration.push_config_json or {}
    return {
        "channel_id": cfg.get("channel_id"),
        "expiry_ms": cfg.get("expiry_ms"),
        "webhook_url": f"{settings.webhook_url}/api/v1/integrations/google/calendar-webhook",
    }


# ── GCal → Avansa: push-notification webhook ─────────────────────
#
# Google Calendar send a POST to this endpoint whenever an event on the
# subscribed calendar changes. The notification body is empty — it only
# signals "something changed". We fetch the delta ourselves.
#
# Security: Google identifies the subscription via X-Goog-Channel-Id, which
# must match a channel_id we issued. Unrecognised channel IDs are rejected.
# There is no shared secret with Google for this endpoint; the obscure channel
# UUID provides sufficient replay-resistance for V1.


@router.post("/google/calendar-webhook", status_code=status.HTTP_200_OK)
async def google_calendar_webhook(
    x_goog_channel_id: str | None = Header(default=None),
    x_goog_resource_state: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    # GCal sends a "sync" ping immediately after subscription to confirm the
    # endpoint is alive. Acknowledge it and do nothing else.
    if x_goog_resource_state == "sync":
        log.info("gcal.webhook.sync_ping channel_id=%s", x_goog_channel_id)
        return {"ok": True}

    if not x_goog_channel_id:
        # Malformed request — no channel ID.
        raise HTTPException(status_code=400, detail="Missing X-Goog-Channel-Id")

    # Look up which integration owns this channel.
    integrations = await db.scalars(
        select(Integration).where(Integration.provider == "google_calendar")
    )
    integration: Integration | None = None
    for row in integrations:
        cfg = row.push_config_json or {}
        if cfg.get("channel_id") == x_goog_channel_id:
            integration = row
            break

    if integration is None:
        # Unknown channel — may be a stale subscription from a previous run.
        log.warning("gcal.webhook.unknown_channel channel_id=%s", x_goog_channel_id)
        return {"ok": True}  # Return 200 so Google doesn't retry

    log.info(
        "gcal.webhook.received business_id=%s resource_state=%s",
        integration.business_id, x_goog_resource_state,
    )

    cfg = integration.push_config_json or {}
    last_sync_at: str | None = cfg.get("last_sync_at")

    # Fetch all events updated since our last sync.
    # showDeleted=True includes events that were cancelled/deleted in GCal.
    try:
        service = _build_service(integration)
        calendar_id = integration.calendar_id or "primary"

        list_kwargs: dict = {
            "calendarId": calendar_id,
            "showDeleted": True,
            "singleEvents": True,
            "orderBy": "updated",
        }
        if last_sync_at:
            list_kwargs["updatedMin"] = last_sync_at

        events_result = service.events().list(**list_kwargs).execute()
        changed_events: list[dict] = events_result.get("items", [])
    except Exception as exc:
        log.error("gcal.webhook.fetch_events_failed business_id=%s error=%s", integration.business_id, exc)
        return {"ok": True}  # Don't make Google retry — we'll catch up on next notification

    # Apply each changed event to the matching Avansa booking (if any).
    for event in changed_events:
        event_id: str = event.get("id", "")
        event_status: str = event.get("status", "")

        booking = await db.scalar(
            select(Booking).where(
                Booking.external_booking_id == event_id,
                Booking.business_id == integration.business_id,
            )
        )
        if booking is None:
            # Event doesn't correspond to an Avansa booking — skip.
            continue

        if event_status == "cancelled" and booking.status != "cancelled":
            # Technician deleted the GCal event — cancel the booking in Avansa.
            # Direct DB write: we are the downstream receiver, not the initiator,
            # so we must NOT call cancel_booking on the adapter (that would push
            # back to GCal and create a feedback loop).
            booking.status = "cancelled"
            log.info(
                "gcal.webhook.booking_cancelled booking_id=%s gcal_event_id=%s",
                booking.id, event_id,
            )

        elif event_status != "cancelled":
            # Technician moved the event — update start/end times in Avansa.
            start_raw = (event.get("start") or {}).get("dateTime")
            end_raw = (event.get("end") or {}).get("dateTime")
            if start_raw and end_raw:
                new_start = datetime.fromisoformat(start_raw).astimezone(timezone.utc)
                new_end = datetime.fromisoformat(end_raw).astimezone(timezone.utc)
                if new_start != booking.start_time or new_end != booking.end_time:
                    booking.start_time = new_start
                    booking.end_time = new_end
                    # Mark sync_status as synced — GCal is already correct.
                    booking.sync_status = "synced"
                    log.info(
                        "gcal.webhook.booking_rescheduled booking_id=%s new_start=%s",
                        booking.id, new_start.isoformat(),
                    )

    # Update last_sync_at so the next webhook only fetches events changed after now.
    now_iso = datetime.now(timezone.utc).isoformat()
    integration.push_config_json = {**cfg, "last_sync_at": now_iso}

    # Auto-renew the subscription if it expires within 2 days.
    # A calendar with no changes never reaches this, so app.services.calendar_jobs
    # also checks every watch on a timer.
    if watch_needs_renewal(cfg, datetime.now(timezone.utc)):
        log.info("gcal.push_subscription.renewing business_id=%s", integration.business_id)
        await _subscribe_gcal_push(integration)

    await db.flush()
    return {"ok": True}


# ── OAuth revocation ─────────────────────────────────────────────


async def _revoke_google_oauth(integration: Integration) -> None:
    """Revoke the OAuth grant at Google for an integration.

    POSTs to Google's RFC-7009 revocation endpoint with the refresh_token
    (preferred — revoking it cascades to every derived access_token), or
    the access_token if no refresh_token is on file. Required by Google API
    Services User Data Policy so that the customer's "Disconnect" click
    removes Avansa from their myaccount.google.com/permissions list.

    Best-effort: any failure (network, already-revoked token, malformed
    response) is logged and swallowed. The local disconnect path that calls
    this must still proceed — the customer's intent ("stop access") is
    satisfied locally regardless, and forcing them to retry because of a
    transient Google issue would be a worse experience than a stale row in
    their permissions page.
    """
    token = integration.refresh_token or integration.access_token
    if not token:
        log.info("gcal.oauth_revoke.skipped reason=no_token_on_record")
        return

    token_kind = "refresh" if integration.refresh_token else "access"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(_GOOGLE_REVOKE_URI, data={"token": token})
    except httpx.HTTPError as exc:
        # Network-level failure (DNS, timeout, TLS). Don't block disconnect.
        log.warning("gcal.oauth_revoke.network_error token_kind=%s err=%s", token_kind, exc)
        return

    # 200 = revoked. 400 with "invalid_token" = already revoked or expired —
    # the desired end-state is the same either way, so treat as success.
    if resp.status_code == 200:
        log.info("gcal.oauth_revoke.ok token_kind=%s", token_kind)
        return
    if resp.status_code == 400 and "invalid_token" in resp.text:
        log.info("gcal.oauth_revoke.already_invalid token_kind=%s", token_kind)
        return
    log.warning(
        "gcal.oauth_revoke.unexpected_status token_kind=%s status=%s body=%s",
        token_kind, resp.status_code, resp.text[:200],
    )


# ── Push-subscription helpers ────────────────────────────────────


async def _subscribe_gcal_push(integration: Integration) -> None:
    """Subscribe to Google Calendar push notifications for this integration.

    Registers a webhook channel so Google POSTs to our endpoint whenever an
    event on the business's calendar changes. Stores the returned channel
    metadata in integration.push_config_json.

    If an old subscription exists it is stopped first to avoid duplicate
    notifications. Errors are logged but not raised — a missing subscription
    degrades gracefully to one-way (Avansa → GCal only) sync.
    """
    if not settings.webhook_url:
        return

    # Stop any existing subscription before creating a new one.
    if integration.push_config_json:
        _stop_gcal_push(integration)

    webhook_endpoint = f"{settings.webhook_url}/api/v1/integrations/google/calendar-webhook"
    channel_id = str(uuid4())  # Fresh UUID so Google treats this as a new channel
    calendar_id = integration.calendar_id or "primary"

    try:
        service = _build_service(integration)
        response = service.events().watch(
            calendarId=calendar_id,
            body={
                "id": channel_id,
                "type": "web_hook",
                "address": webhook_endpoint,
            },
        ).execute()

        integration.push_config_json = {
            "channel_id": response["id"],
            "resource_id": response["resourceId"],
            # expiration is an epoch-millisecond timestamp string from Google
            "expiry_ms": int(response.get("expiration", 0)),
            "last_sync_at": datetime.now(timezone.utc).isoformat(),
        }
        log.info(
            "gcal.push_subscription.created business_id=%s channel_id=%s",
            integration.business_id, channel_id,
        )
    except Exception as exc:
        # Non-fatal — Avansa → GCal sync still works without this.
        log.warning(
            "gcal.push_subscription.failed business_id=%s error=%s",
            integration.business_id, exc,
        )


def _stop_gcal_push(integration: Integration) -> None:  # sync — no db needed, pure API call
    """Stop an existing GCal push-notification subscription.

    Called on disconnect and before renewing an expiring subscription.
    Errors are swallowed — a dangling subscription just means a few extra
    webhook pings that the handler will ignore (unknown channel_id).
    """
    cfg = integration.push_config_json or {}
    channel_id = cfg.get("channel_id")
    resource_id = cfg.get("resource_id")
    if not channel_id or not resource_id:
        return

    try:
        service = _build_service(integration)
        service.channels().stop(
            body={"id": channel_id, "resourceId": resource_id}
        ).execute()
        log.info("gcal.push_subscription.stopped channel_id=%s", channel_id)
    except Exception as exc:
        log.warning("gcal.push_subscription.stop_failed channel_id=%s error=%s", channel_id, exc)
