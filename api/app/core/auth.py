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
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models import Business, ToolLog

ACTING_BUSINESS_HEADER = "X-Avansa-Acting-Business-Id"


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
_DEV_USER_EMAIL = "mike@mikeshvac.example.com"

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


def _verify_supabase_jwt(token: str) -> AuthUser:
    """Verify a Supabase JWT and return the user.

    Supabase JWTs are HS256-signed with the project's JWT secret. The payload
    includes ``sub`` (user id), ``email``, and custom claims we add via
    Supabase triggers (``business_id``, ``role``, ``platform_admin``).
    """
    if not settings.supabase_jwt_secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Auth not configured (SUPABASE_JWT_SECRET missing)",
        )
    try:
        payload = jwt.decode(
            token,
            settings.supabase_jwt_secret,
            algorithms=["HS256"],
            audience="authenticated",
        )
    except jwt.InvalidTokenError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid auth token: {e}",
        ) from e

    try:
        return AuthUser(
            id=UUID(payload["sub"]),
            email=payload["email"],
            business_id=UUID(payload["business_id"]),
            role=payload.get("role", "staff"),
            platform_admin=bool(payload.get("platform_admin", False)),
        )
    except (KeyError, ValueError) as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token missing required claims: {e}",
        ) from e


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
        user = _verify_supabase_jwt(token)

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
