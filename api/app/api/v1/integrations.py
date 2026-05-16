"""Google Calendar OAuth integration endpoints.

Flow:
  1. GET  /integrations/google/auth-url  → returns consent URL; front-end redirects user there
  2. GET  /integrations/google/callback  → Google redirects here with ?code=; exchange + save tokens
  3. GET  /integrations               → list active integrations for the business
  4. DELETE /integrations/google      → disconnect; re-label upcoming bookings to native
"""

from __future__ import annotations

import logging
import urllib.parse
from datetime import datetime, timedelta, timezone
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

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
FRONTEND_SETTINGS_URL = "http://localhost:3000/settings?tab=integrations"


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
        "state": str(user.business_id),
    }
    return {"url": f"{_GOOGLE_AUTH_URI}?{urllib.parse.urlencode(params)}"}


# ── Connect: OAuth callback ──────────────────────────────────────


@router.get("/google/callback")
async def google_callback(
    code: str = Query(...),
    state: str = Query(...),  # business_id
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    _require_google_config()

    try:
        business_id = UUID(state)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid state parameter.")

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
    else:
        db.add(
            Integration(
                business_id=business_id,
                provider="google_calendar",
                access_token=access_token,
                refresh_token=refresh_token,
                token_expiry=expiry,
            )
        )

    await db.commit()
    return RedirectResponse(url=f"{FRONTEND_SETTINGS_URL}&connected=1")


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

    # Re-label upcoming google_calendar bookings back to native.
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
