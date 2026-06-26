"""Supabase admin client — server-only.

Wraps the two Supabase auth REST endpoints we need:

  * ``POST /auth/v1/invite``      — send a magic-link invite to an email.
  * ``POST /auth/v1/admin/users`` — create a user directly (used by the
    demo-seed pipeline; not on regular invite flows).

Both require the ``service_role`` key, which is server-secret and must never
hit the browser. When ``SUPABASE_SERVICE_ROLE_KEY`` is unset (local dev
without Supabase wired up), we **degrade gracefully**: we return a stub
result with a placeholder UUID and a synthetic invite link, so the admin /
team UIs still function end-to-end against the local DB. The caller's User
row is created in our own ``users`` table regardless; the first sign-in
back-fill in ``auth.py`` will link it to a real Supabase identity later.

Usage:

    from app.services.supabase_admin import SupabaseAdmin

    admin = SupabaseAdmin()
    result = await admin.invite_user(email="staff@biz.com")
    # result.user_id, result.invite_url
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import httpx
import structlog

from app.core.config import settings

log = structlog.get_logger("avansa.supabase_admin")


class SupabaseAdminError(RuntimeError):
    """Supabase rejected an admin call. ``status`` is the upstream HTTP code so
    callers can surface a clean error instead of letting it become a raw 500."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"Supabase {status}: {detail}")
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class InviteResult:
    """Outcome of a Supabase admin invite or create."""

    user_id: str  # Supabase auth.users.id (UUID string)
    email: str
    invite_url: str | None  # magic link to send (may be None for createUser)
    via_stub: bool  # True when Supabase isn't configured and we faked it


class SupabaseAdmin:
    """Thin async wrapper. One instance per request is fine; httpx pool is
    process-level."""

    def __init__(
        self,
        *,
        url: str | None = None,
        service_role_key: str | None = None,
    ) -> None:
        self._url = (url or settings.supabase_url or "").rstrip("/")
        self._key = service_role_key or settings.supabase_service_role_key

    @property
    def configured(self) -> bool:
        return bool(self._url and self._key)

    def _headers(self) -> dict[str, str]:
        return {
            "apikey": self._key or "",
            "Authorization": f"Bearer {self._key or ''}",
            "Content-Type": "application/json",
        }

    async def invite_user(self, *, email: str, redirect_to: str | None = None) -> InviteResult:
        """Send an invite email to ``email`` and return the Supabase user id.

        If Supabase isn't configured, returns a stub result with a synthetic
        UUID so local dev flows keep working.
        """
        if not self.configured:
            stub_id = str(uuid.uuid4())
            log.warning(
                "supabase_admin.invite.stub",
                email=email,
                reason="SUPABASE_SERVICE_ROLE_KEY not set",
            )
            return InviteResult(
                user_id=stub_id,
                email=email,
                invite_url=None,
                via_stub=True,
            )

        body: dict[str, object] = {"email": email}
        if redirect_to:
            body["data"] = {"redirect_to": redirect_to}

        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{self._url}/auth/v1/invite",
                json=body,
                headers=self._headers(),
            )
        if resp.status_code >= 400:
            log.warning(
                "supabase_admin.invite.failed",
                status=resp.status_code,
                # Log only first 200 chars — bodies can include user data.
                body=resp.text[:200],
            )
            raise SupabaseAdminError(resp.status_code, resp.text[:200])

        payload = resp.json()
        user = payload.get("user") or payload
        user_id = str(user.get("id") or "")
        return InviteResult(
            user_id=user_id,
            email=email,
            # Supabase doesn't return the magic link in the invite response by
            # default — it emails it. We just return None and trust the email.
            invite_url=payload.get("action_link"),
            via_stub=False,
        )

    async def create_user(
        self,
        *,
        email: str,
        password: str,
        email_confirm: bool = True,
    ) -> InviteResult:
        """Create a Supabase user directly with email + password. Used by
        non-interactive scripts (seed). For human onboarding, prefer
        ``invite_user``."""
        if not self.configured:
            stub_id = str(uuid.uuid4())
            log.warning(
                "supabase_admin.create.stub",
                email=email,
                reason="SUPABASE_SERVICE_ROLE_KEY not set",
            )
            return InviteResult(
                user_id=stub_id,
                email=email,
                invite_url=None,
                via_stub=True,
            )

        body = {
            "email": email,
            "password": password,
            "email_confirm": email_confirm,
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{self._url}/auth/v1/admin/users",
                json=body,
                headers=self._headers(),
            )
        if resp.status_code >= 400:
            log.warning(
                "supabase_admin.create.failed",
                status=resp.status_code,
                body=resp.text[:200],
            )
            raise SupabaseAdminError(resp.status_code, resp.text[:200])
        payload = resp.json()
        return InviteResult(
            user_id=str(payload.get("id") or ""),
            email=email,
            invite_url=None,
            via_stub=False,
        )
