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
from urllib.parse import quote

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
    # True when Supabase already had an auth identity for this email, so an
    # *invite* couldn't be issued. The caller should (re-)create the local
    # membership row.
    already_registered: bool = False
    # True when, on the already_registered path, we sent a password-reset email
    # instead — so the invitee still gets a fresh, working set-password link.
    recovery_sent: bool = False


def _is_email_exists(resp: httpx.Response) -> bool:
    """True if a Supabase auth error means the email is already registered.

    GoTrue returns ``{"error_code": "email_exists"}`` (newer) or a message like
    "A user with this email address has already been registered" (older). We
    match either so the behaviour survives a GoTrue version bump.
    """
    try:
        data = resp.json()
    except ValueError:
        return "already been registered" in resp.text.lower()
    return data.get("error_code") == "email_exists" or (
        "already been registered" in str(data.get("msg", "")).lower()
    )


def invite_redirect_url() -> str:
    """Where the invitee lands after clicking the Supabase invite/reset link:
    the dashboard's "set your password" page. Must also be allow-listed in
    Supabase → Authentication → URL Configuration → Redirect URLs."""
    return f"{settings.frontend_base_url.rstrip('/')}/auth/set-password"


class SupabaseAdmin:
    """Thin async wrapper around the Supabase auth REST API.

    Each call opens and closes its own short-lived ``httpx.AsyncClient`` — there
    is no shared/process-level connection pool. That's fine for these endpoints:
    they're cold, human-triggered admin paths (invite / recover / create), not a
    hot request path, so a per-call client isn't worth the lifecycle management
    of a shared one. One instance per request is therefore also fine.
    """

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

    def _auth_url(self, path: str, redirect_to: str | None = None) -> str:
        """Build a GoTrue URL, appending ``redirect_to`` as a query param.

        Supabase expects the post-verification destination as a ``redirect_to``
        **query param** — NOT inside the JSON body's ``data`` (which is user
        metadata). Without it the link falls back to the project's Site URL and
        drops the user on a dead-end ``/login`` page.
        """
        url = f"{self._url}{path}"
        if redirect_to:
            url = f"{url}?redirect_to={quote(redirect_to, safe='')}"
        return url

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
        url = self._auth_url("/auth/v1/invite", redirect_to)

        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                url,
                json=body,
                headers=self._headers(),
            )
        if resp.status_code >= 400:
            # A pre-existing Supabase identity (422 email_exists) isn't a real
            # failure — it happens when a removed user is re-invited (we delete
            # only the local row, not the shared Supabase auth user, which may
            # back other businesses). Treat it as "already registered" so the
            # caller can re-create the local membership instead of erroring.
            if resp.status_code == 422 and _is_email_exists(resp):
                # Supabase won't (re-)invite an existing identity, but the
                # invitee still needs an actionable email — send a password
                # reset so they get a fresh set-password link.
                #
                # Re-adding the local membership has *already* effectively
                # succeeded; the recovery email is best-effort on top. So if the
                # email can't go out (rate limit, an unconfirmed identity GoTrue
                # refuses to recover, etc.) we don't 502 the whole re-add — we
                # report ``recovery_sent=False`` truthfully and let the caller
                # fall back to "sign in with your existing password / Forgot
                # password". ``recovery_sent`` therefore reflects what actually
                # happened rather than a hardcoded optimism.
                #
                # Caveat: a GoTrue that returns 2xx from /recover *without*
                # delivering a usable email (version-dependent for unconfirmed
                # accounts) would still report True. Resending the invite is the
                # documented remedy — see docs/SUPABASE_SETUP.md.
                recovery_sent = False
                try:
                    recovery_sent = await self.send_recovery(email=email, redirect_to=redirect_to)
                except SupabaseAdminError as e:
                    log.warning(
                        "supabase_admin.invite.recovery_failed",
                        email=email,
                        status=e.status,
                        detail=e.detail,
                    )
                return InviteResult(
                    user_id="",
                    email=email,
                    invite_url=None,
                    via_stub=False,
                    already_registered=True,
                    recovery_sent=recovery_sent,
                )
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

    async def send_recovery(self, *, email: str, redirect_to: str | None = None) -> bool:
        """Send a password-reset ("recovery") email. Used as the re-invite path
        for an email that already has a Supabase identity, and reusable for any
        admin-triggered "resend set-password link" action.

        Returns False (no-op) when Supabase isn't configured; raises
        ``SupabaseAdminError`` on a real failure (e.g. email rate limit) so the
        caller can surface why no email went out.
        """
        if not self.configured:
            log.warning(
                "supabase_admin.recover.stub",
                email=email,
                reason="SUPABASE_SERVICE_ROLE_KEY not set",
            )
            return False

        url = self._auth_url("/auth/v1/recover", redirect_to)

        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json={"email": email}, headers=self._headers())
        if resp.status_code >= 400:
            log.warning(
                "supabase_admin.recover.failed",
                status=resp.status_code,
                body=resp.text[:200],
            )
            raise SupabaseAdminError(resp.status_code, resp.text[:200])
        return True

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
