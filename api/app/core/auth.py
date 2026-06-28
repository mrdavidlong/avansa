"""Authentication and platform-admin impersonation.

V1: verify Supabase JWTs server-side using the project's JWT secret. For dev
ergonomics, if ``ENV=dev`` and no ``Authorization`` header is present we
return a hard-coded user matching the seed business.

Platform admin (``platform_admin=True``) is a privileged staff role. When the
``X-Avansa-Acting-Business-Id`` header is set and the caller is a platform
admin, ``business_id`` on the returned ``AuthUser`` is swapped to the target
business so the rest of the API filters as if the admin were a member of that
tenant. Every switch is recorded to ``tool_logs`` for accountability.
"""

from dataclasses import dataclass, field
from uuid import UUID

import jwt
from fastapi import Depends, Header, HTTPException, status
from jwt import PyJWKClient
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models import Business, ToolLog, User

ACTING_BUSINESS_HEADER = "X-Avansa-Acting-Business-Id"

# Lazily-constructed JWKS client. Built once per process on first auth request
# (PyJWKClient handles fetch + in-memory caching of signing keys internally).
_jwks_client: PyJWKClient | None = None


def _get_jwks_client() -> PyJWKClient:
    """Return a process-singleton JWKS client for the configured Supabase project.

    Supabase publishes asymmetric signing keys at
    ``<SUPABASE_URL>/auth/v1/.well-known/jwks.json``. We verify ES256-signed
    user JWTs against the public key in that document; the private key never
    leaves Supabase, so even a leaked backend secret can't forge tokens.
    """
    global _jwks_client
    if _jwks_client is None:
        if not settings.supabase_url:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Auth not configured (SUPABASE_URL missing)",
            )
        url = settings.supabase_url.rstrip("/")
        _jwks_client = PyJWKClient(f"{url}/auth/v1/.well-known/jwks.json")
    return _jwks_client


@dataclass
class AuthUser:
    """Lightweight authenticated-user object passed to route handlers.

    ``business_id`` is the *effective* business context for the request — for
    a regular user it always equals the user's own business; for a platform
    admin acting via header it equals the target business.

    ``home_business_id`` is the user's own membership. Equals ``business_id``
    unless the admin is currently impersonating another tenant.

    ``memberships`` maps every business the user belongs to → their role there.
    One person (one email / Supabase identity) can be a member of several
    businesses, so this lets a non-admin switch among *their own* tenants via
    the acting-business header (see ``get_current_user``). Defaults to the
    single home membership when not supplied.
    """

    id: UUID
    email: str
    business_id: UUID
    role: str  # owner | staff
    platform_admin: bool = False
    memberships: dict[UUID, str] = field(default_factory=dict)
    home_business_id: UUID = field(init=False)

    def __post_init__(self) -> None:
        self.home_business_id = self.business_id
        if not self.memberships:
            self.memberships = {self.business_id: self.role}


# Hard-coded dev user — keeps endpoints functional before Supabase is wired in.
# Matches the seed.py "Mike's HVAC" business owner.
_DEV_USER_ID = UUID("11111111-1111-1111-1111-111111111111")
_DEV_BUSINESS_ID = UUID("22222222-2222-2222-2222-222222222222")
_DEV_USER_EMAIL = "avansa.biz1@gmail.com"

# Hard-coded dev platform admin — opt in via X-Avansa-Dev-Admin: 1 in dev mode.
# Lets David exercise the switcher locally without standing up Supabase.
_DEV_ADMIN_ID = UUID("11111111-1111-1111-1111-111111111112")
_DEV_ADMIN_EMAIL = "david@avansa.ai"


def _dev_user(as_admin: bool) -> AuthUser:
    if as_admin:
        return AuthUser(
            id=_DEV_ADMIN_ID,
            email=_DEV_ADMIN_EMAIL,
            business_id=_DEV_BUSINESS_ID,
            role="owner",
            platform_admin=True,
        )
    return AuthUser(
        id=_DEV_USER_ID,
        email=_DEV_USER_EMAIL,
        business_id=_DEV_BUSINESS_ID,
        role="owner",
        platform_admin=False,
    )


def _decode_supabase_jwt(token: str) -> dict:
    """Verify the JWT signature and return the decoded payload.

    Supabase user JWTs are ES256-signed; the public key is fetched once from
    the project's JWKS endpoint and cached in-process. The payload always
    includes ``sub`` (Supabase user id) and ``email``. Custom claims
    (``business_id``, ``role``, ``platform_admin``) are optional — if absent,
    the caller falls back to a DB lookup keyed by ``sub`` (see
    ``_resolve_business_membership``).
    """
    client = _get_jwks_client()
    try:
        signing_key = client.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["ES256"],
            audience="authenticated",
        )
    except jwt.InvalidTokenError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid auth token: {e}",
        ) from e
    except jwt.PyJWKClientError as e:
        # JWKS endpoint unreachable or returned no matching key. 503 rather
        # than 500 — the caller's request was well-formed; our upstream is
        # the problem.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"JWKS fetch failed: {e}",
        ) from e


async def _resolve_business_membership(
    db: AsyncSession,
    auth_provider_id: str,
    email: str,
) -> tuple[UUID, str, bool, dict[UUID, str]]:
    """Look up the business membership (business_id, role, platform_admin) for
    a Supabase user.

    Used when the JWT lacks custom claims (Supabase doesn't inject them by
    default; configuring an Auth Hook is optional).

    A single Supabase identity (one verified email) can back **several** local
    memberships — one ``users`` row per business — because removing a user
    deletes only the local row, not the shared Supabase auth user. So we cannot
    assume a unique row: we fetch *every* row matching the Supabase id OR the
    email, then pick a deterministic home business. Using ``scalar_one_or_none``
    here would raise ``MultipleResultsFound`` and 500 the login.

    Home selection is "most recently linked": prefer a row already linked to
    this Supabase id (the membership the user last authenticated through),
    falling back to the oldest membership. We then link that home row so the
    next login resolves by the faster, unforgeable ``auth_provider_id`` path.
    We deliberately link only the home row (not every matched row) to preserve
    that "which business did they log in through" signal across logins.

    Raises 401 if no matching user row exists.
    """
    rows = (
        (
            await db.execute(
                select(User)
                .where(
                    or_(
                        User.auth_provider_id == auth_provider_id,
                        User.email == email,
                    )
                )
                .order_by(User.created_at)
            )
        )
        .scalars()
        .all()
    )

    if not rows:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user has no business membership",
        )

    linked = [r for r in rows if r.auth_provider_id == auth_provider_id]
    home = linked[0] if linked else rows[0]

    # Backfill the verified Supabase id onto the home row so the next login
    # matches by UUID. (The JWT signature is already verified, so ``email`` —
    # unique per Supabase project — is a trustworthy one-time link.)
    if home.auth_provider_id != auth_provider_id:
        home.auth_provider_id = auth_provider_id
        await db.flush()

    # platform_admin is a property of the person, not a single membership, so
    # it holds if *any* of the user's rows carries the flag.
    platform_admin = any(r.platform_admin for r in rows)
    # Every business this identity belongs to → its role, so a non-admin can
    # switch among their own tenants (get_current_user honors the header only
    # for businesses present here).
    memberships = {r.business_id: r.role for r in rows}
    return (home.business_id, home.role, platform_admin, memberships)


async def _auth_user_from_jwt(token: str, db: AsyncSession) -> AuthUser:
    """Decode a Supabase JWT and resolve it to an AuthUser.

    Strategy:
      1. Verify signature; require ``sub`` and ``email``.
      2. If ``business_id`` and ``role`` are present as custom claims, use
         them directly (fast path — no DB hit).
      3. Otherwise, look up business membership in the DB by ``sub``.
    """
    payload = _decode_supabase_jwt(token)

    try:
        sub = payload["sub"]
        email = payload["email"]
        user_id = UUID(sub)
    except (KeyError, ValueError) as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token missing required claims: {e}",
        ) from e

    claim_biz = payload.get("business_id")
    claim_role = payload.get("role")
    if claim_biz and claim_role:
        try:
            business_id = UUID(claim_biz)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid business_id claim: {e}",
            ) from e
        return AuthUser(
            id=user_id,
            email=email,
            business_id=business_id,
            role=claim_role,
            platform_admin=bool(payload.get("platform_admin", False)),
        )

    business_id, role, platform_admin, memberships = await _resolve_business_membership(
        db, auth_provider_id=sub, email=email
    )
    return AuthUser(
        id=user_id,
        email=email,
        business_id=business_id,
        role=role,
        platform_admin=platform_admin,
        memberships=memberships,
    )


async def get_current_user(
    authorization: str | None = Header(default=None),
    acting_business_id: str | None = Header(default=None, alias=ACTING_BUSINESS_HEADER),
    dev_admin: str | None = Header(default=None, alias="X-Avansa-Dev-Admin"),
    db: AsyncSession = Depends(get_db),
) -> AuthUser:
    """FastAPI dependency. Returns dev user in dev env without auth header.

    ``X-Avansa-Acting-Business-Id`` switches the *effective* business for the
    request, with two distinct authorities:

    * **Platform admin** — may act as *any* business (cross-tenant
      impersonation). The target is validated (404 if missing) and every switch
      writes a ``ToolLog`` row tagged ``admin_business_switch`` so impersonation
      is auditable.
    * **Regular user** — may act only as a business they're a *member* of, to
      move between their own tenants. ``business_id`` and ``role`` are swapped
      to that membership; no audit row (it's their own data, not impersonation).

    Any other case — a non-member target, a malformed value from a non-admin —
    is treated as **inert and ignored** rather than 403'd. The header is almost
    always a stale cookie left by a prior admin session on the same browser, and
    403'ing it would brick the dashboard for the next user until they manually
    cleared the cookie.
    """
    if settings.env == "dev" and not authorization:
        user = _dev_user(as_admin=bool(dev_admin))
    else:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or malformed Authorization header",
            )
        token = authorization.split(" ", 1)[1]
        user = await _auth_user_from_jwt(token, db)

    if acting_business_id:
        try:
            target: UUID | None = UUID(acting_business_id)
        except ValueError as e:
            # A malformed value is only an error for an admin actively trying to
            # impersonate; for anyone else it's an inert/stale cookie — ignore.
            if user.platform_admin:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid {ACTING_BUSINESS_HEADER} header",
                ) from e
            target = None

        if target is not None and user.platform_admin:
            # Cross-tenant impersonation: validate + audit.
            if await db.get(Business, target) is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Business {target} not found",
                )
            if target != user.business_id:
                original = user.business_id
                user.business_id = target
                db.add(
                    ToolLog(
                        business_id=target,
                        tool_name="admin_business_switch",
                        input_json={
                            "actor_user_id": str(user.id),
                            "actor_email": user.email,
                            "original_business_id": str(original),
                            "target_business_id": str(target),
                        },
                        output_json={"ok": True},
                    )
                )
                # Flush so the row exists in the session; the request's get_db
                # dependency commits on successful return.
                await db.flush()
        elif target is not None and target in user.memberships:
            # Member moving between their own tenants: swap business + role.
            user.business_id = target
            user.role = user.memberships[target]

    return user


async def require_owner(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    """Dependency that gates owner-only routes."""
    if user.role != "owner" and not user.platform_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner role required",
        )
    return user


async def require_platform_admin(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    """Dependency that gates Avansa-staff-only routes (e.g. /admin/*)."""
    if not user.platform_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform admin required",
        )
    return user
