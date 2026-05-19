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
from sqlalchemy import select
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
    """

    id: UUID
    email: str
    business_id: UUID
    role: str  # owner | staff
    platform_admin: bool = False
    home_business_id: UUID = field(init=False)

    def __post_init__(self) -> None:
        self.home_business_id = self.business_id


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
) -> tuple[UUID, str, bool]:
    """Look up the business membership (business_id, role, platform_admin) for
    a Supabase user.

    Used when the JWT lacks custom claims (Supabase doesn't inject them by
    default; configuring an Auth Hook is optional). We prefer matching on
    ``auth_provider_id`` (the Supabase user UUID — opaque and unforgeable
    once the JWT signature is verified). If that fails, we fall back to
    ``email`` and write the ``auth_provider_id`` so subsequent logins are
    fast.

    Raises 401 if no matching user row exists.
    """
    # Preferred: match by Supabase user UUID stored in users.auth_provider_id.
    user_row = (
        await db.execute(select(User).where(User.auth_provider_id == auth_provider_id))
    ).scalar_one_or_none()

    # Fallback: match by email (one-time, e.g. right after Supabase user was
    # created but before the seed/back-fill linked them).
    if user_row is None:
        user_row = (
            await db.execute(select(User).where(User.email == email))
        ).scalar_one_or_none()
        if user_row is not None and user_row.auth_provider_id != auth_provider_id:
            user_row.auth_provider_id = auth_provider_id
            await db.flush()

    if user_row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user has no business membership",
        )

    return (user_row.business_id, user_row.role, bool(user_row.platform_admin))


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

    business_id, role, platform_admin = await _resolve_business_membership(
        db, auth_provider_id=sub, email=email
    )
    return AuthUser(
        id=user_id,
        email=email,
        business_id=business_id,
        role=role,
        platform_admin=platform_admin,
    )


async def get_current_user(
    authorization: str | None = Header(default=None),
    acting_business_id: str | None = Header(default=None, alias=ACTING_BUSINESS_HEADER),
    dev_admin: str | None = Header(default=None, alias="X-Avansa-Dev-Admin"),
    db: AsyncSession = Depends(get_db),
) -> AuthUser:
    """FastAPI dependency. Returns dev user in dev env without auth header.

    If ``X-Avansa-Acting-Business-Id`` is set *and* the caller is a platform
    admin, the returned ``AuthUser.business_id`` is swapped to the target. A
    ``ToolLog`` row tagged ``admin_business_switch`` is written on the shared
    request session so the audit commits with the request.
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
            target = UUID(acting_business_id)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid {ACTING_BUSINESS_HEADER} header",
            ) from e

        if not user.platform_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"{ACTING_BUSINESS_HEADER} requires platform_admin",
            )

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
