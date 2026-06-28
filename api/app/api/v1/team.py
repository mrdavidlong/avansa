"""Team management endpoints — owner-only.

Owners manage their business's user list:

  GET    /api/v1/team/users          → list users in caller's business
  POST   /api/v1/team/users/invite   → invite a staff (or owner) user
  DELETE /api/v1/team/users/{id}     → remove a user (can't delete self)

Tenant isolation: every query filters by ``user.business_id``. There is no
admin path here — platform admins use ``/api/v1/admin/...`` for cross-tenant
operations.

When the same email is invited twice in the same business, we return the
existing row (idempotent) instead of issuing a new Supabase invite.
"""

from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user, require_owner
from app.core.database import get_db
from app.models import User
from app.schemas import UserInviteRequest, UserInviteResponse, UserRead
from app.services.supabase_admin import (
    SupabaseAdmin,
    SupabaseAdminError,
    invite_redirect_url,
)

log = structlog.get_logger("avansa.team")
router = APIRouter()


@router.get("/users", response_model=list[UserRead])
async def list_team_users(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[UserRead]:
    """List all users in the caller's business. Any signed-in user can read."""
    rows = (
        (
            await db.execute(
                select(User)
                .where(User.business_id == user.business_id)
                .order_by(User.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    return [UserRead.model_validate(r) for r in rows]


@router.post(
    "/users/invite",
    response_model=UserInviteResponse,
    status_code=status.HTTP_201_CREATED,
)
async def invite_team_user(
    body: UserInviteRequest,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> UserInviteResponse:
    """Invite a user to the caller's business. Owner-only.

    Default role is ``staff``. Owners can also invite additional owners by
    setting ``role="owner"`` (V1.5+ may restrict this to platform admins).
    """
    existing = (
        await db.execute(
            select(User).where(User.business_id == user.business_id, User.email == body.email)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return UserInviteResponse(
            user=UserRead.model_validate(existing),
            invite_url=None,
            via_stub=False,
            already_member=True,
        )

    admin_client = SupabaseAdmin()
    try:
        invite = await admin_client.invite_user(email=body.email, redirect_to=invite_redirect_url())
    except SupabaseAdminError as e:
        # Surface a clean, CORS-safe error the dashboard can show, rather than
        # letting it bubble up as an opaque 500 ("Failed to fetch" in-browser).
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Couldn't send the Supabase invite: {e.detail}",
        ) from e

    new_user = User(
        business_id=user.business_id,
        email=body.email,
        role=body.role,
        auth_provider_id=invite.user_id or None,
    )
    db.add(new_user)
    await db.flush()
    await db.refresh(new_user)

    log.info(
        "team.invite.created",
        business_id=str(user.business_id),
        invitee=body.email,
        role=body.role,
        actor_email=user.email,
        via_stub=invite.via_stub,
    )
    return UserInviteResponse(
        user=UserRead.model_validate(new_user),
        invite_url=invite.invite_url,
        via_stub=invite.via_stub,
        already_registered=invite.already_registered,
        recovery_sent=invite.recovery_sent,
    )


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_team_user(
    user_id: str,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Remove a user from the caller's business. Can't delete self.

    Note: this currently only deletes the Avansa-side ``users`` row. The
    Supabase identity (if any) remains; revoke that separately. We accept
    the gap for V1 — the user can't access the business without a matching
    ``users`` row.
    """
    try:
        target_uuid = UUID(user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid user id: {e}") from e

    if target_uuid == user.id:
        raise HTTPException(
            status_code=400,
            detail="You can't remove yourself. Have another owner do it.",
        )

    target = (
        await db.execute(
            select(User).where(User.id == target_uuid, User.business_id == user.business_id)
        )
    ).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found in this business")

    await db.delete(target)
    await db.flush()
    log.info(
        "team.user.removed",
        business_id=str(user.business_id),
        removed_user_id=str(target_uuid),
        actor_email=user.email,
    )
