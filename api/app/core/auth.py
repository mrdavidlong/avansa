"""Authentication stub.

V1: verify Supabase JWTs server-side using the project's JWT secret.
For now, this is a stub that returns a fake user in dev so the rest of the
API can be wired up. Swap in real JWT verification before any external traffic.
"""

from dataclasses import dataclass
from uuid import UUID

import jwt
from fastapi import Depends, Header, HTTPException, status

from app.core.config import settings


@dataclass
class AuthUser:
    """Lightweight authenticated-user object passed to route handlers."""

    id: UUID
    email: str
    business_id: UUID
    role: str  # owner | staff


# Hard-coded dev user — keeps endpoints functional before Supabase is wired in.
# Matches the seed.py "Mike's HVAC" business owner.
_DEV_USER = AuthUser(
    id=UUID("11111111-1111-1111-1111-111111111111"),
    email="mike@mikeshvac.example.com",
    business_id=UUID("22222222-2222-2222-2222-222222222222"),
    role="owner",
)


def _verify_supabase_jwt(token: str) -> AuthUser:
    """Verify a Supabase JWT and return the user.

    Supabase JWTs are HS256-signed with the project's JWT secret. The payload
    includes `sub` (user id), `email`, and custom claims we'll add via Supabase
    triggers (business_id, role).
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
        )
    except (KeyError, ValueError) as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token missing required claims: {e}",
        ) from e


async def get_current_user(
    authorization: str | None = Header(default=None),
) -> AuthUser:
    """FastAPI dependency. Returns dev user in dev env without auth header."""
    if settings.env == "dev" and not authorization:
        return _DEV_USER

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed Authorization header",
        )
    token = authorization.split(" ", 1)[1]
    return _verify_supabase_jwt(token)


async def require_owner(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    """Dependency that gates owner-only routes."""
    if user.role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner role required",
        )
    return user
