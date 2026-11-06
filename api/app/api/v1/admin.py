"""Platform-admin endpoints.

These routes are restricted to Avansa staff (``platform_admin=True``). They
cross tenant boundaries by design, so non-admins receive ``403`` and every
read is intended to be paired with the per-request audit trail produced by
``get_current_user`` whenever the actor uses
``X-Avansa-Acting-Business-Id`` to act-as a tenant.
"""

from uuid import UUID

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, require_platform_admin
from app.core.database import get_db
from app.models import Business, ToolLog, User, default_business_settings
from app.schemas import (
    BusinessCreate,
    BusinessRead,
    PaginatedBusinesses,
    UserInviteRequest,
    UserInviteResponse,
    UserRead,
)
from app.services import phone_numbers
from app.services.supabase_admin import (
    SupabaseAdmin,
    SupabaseAdminError,
    invite_redirect_url,
)

log = structlog.get_logger("avansa.admin")
router = APIRouter()


@router.get("/businesses", response_model=PaginatedBusinesses)
async def list_all_businesses(
    _: AuthUser = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> PaginatedBusinesses:
    """List every business in the system, paginated. Admin-only."""
    total = await db.scalar(select(func.count()).select_from(Business))
    stmt = select(Business).order_by(Business.created_at.desc()).limit(limit).offset(offset)
    rows = (await db.execute(stmt)).scalars().all()
    return PaginatedBusinesses(
        items=[BusinessRead.model_validate(b) for b in rows],
        total=int(total or 0),
        limit=limit,
        offset=offset,
    )


@router.post("/businesses", response_model=BusinessRead, status_code=status.HTTP_201_CREATED)
async def create_business(
    body: BusinessCreate,
    user: AuthUser = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
) -> BusinessRead:
    """Create a new business (tenant). Admin-only.

    Default settings are merged from ``default_business_settings()`` so
    every tenant starts with the same baseline configuration; the caller's
    ``settings_json`` overrides any keys they care to set.
    """
    merged_settings = {**default_business_settings(), **(body.settings_json or {})}

    biz = Business(
        name=body.name,
        vertical=body.vertical,
        timezone=body.timezone,
        business_phone=body.business_phone,
        plan=body.plan,
        settings_json=merged_settings,
    )
    db.add(biz)
    await db.flush()
    await db.refresh(biz)

    # Audit trail — every admin tenant-create is logged so we can see who
    # onboarded which customer when.
    db.add(
        ToolLog(
            business_id=biz.id,
            tool_name="admin_business_create",
            input_json={
                "actor_user_id": str(user.id),
                "actor_email": user.email,
                "name": body.name,
                "vertical": body.vertical,
            },
            output_json={"business_id": str(biz.id)},
        )
    )

    log.info(
        "admin.business.created",
        business_id=str(biz.id),
        actor_email=user.email,
    )
    return BusinessRead.model_validate(biz)


@router.post(
    "/businesses/{business_id}/owner",
    response_model=UserInviteResponse,
    status_code=status.HTTP_201_CREATED,
)
async def invite_owner_to_business(
    business_id: str,
    body: UserInviteRequest,
    user: AuthUser = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
) -> UserInviteResponse:
    """Create the initial owner User for a business and send a Supabase
    magic-link invite. Admin-only.

    If a user row with this email already exists in this business, it is
    returned as-is (idempotent). A new Supabase identity is not re-issued.
    """
    try:
        biz_uuid = UUID(business_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid business id: {e}") from e

    biz = await db.get(Business, biz_uuid)
    if biz is None:
        raise HTTPException(status_code=404, detail="Business not found")

    # Idempotent: same email in same biz returns the existing row.
    existing = (
        await db.execute(select(User).where(User.business_id == biz_uuid, User.email == body.email))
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
        # Clean, CORS-safe error instead of an opaque 500 in the browser.
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Couldn't send the Supabase invite: {e.detail}",
        ) from e

    new_user = User(
        business_id=biz_uuid,
        email=body.email,
        role="owner",  # this endpoint is for the initial owner only
        auth_provider_id=invite.user_id or None,
    )
    db.add(new_user)
    await db.flush()
    await db.refresh(new_user)

    db.add(
        ToolLog(
            business_id=biz_uuid,
            tool_name="admin_owner_invite",
            input_json={
                "actor_user_id": str(user.id),
                "actor_email": user.email,
                "invitee_email": body.email,
            },
            output_json={
                "user_id": str(new_user.id),
                "supabase_user_id": invite.user_id,
                "via_stub": invite.via_stub,
            },
        )
    )

    log.info(
        "admin.owner.invited",
        business_id=str(biz_uuid),
        invitee=body.email,
        via_stub=invite.via_stub,
    )
    return UserInviteResponse(
        user=UserRead.model_validate(new_user),
        invite_url=invite.invite_url,
        via_stub=invite.via_stub,
        already_registered=invite.already_registered,
        recovery_sent=invite.recovery_sent,
    )


@router.post("/businesses/{business_id}/release-phone")
async def release_business_phone(
    business_id: UUID,
    user: AuthUser = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str | None]:
    """Release a business's AI phone line. Admin-only.

    For a business leaving the phone channel (e.g. keeping only web chat) or
    leaving Avansa. Removes the number from Vapi so calls stop, releases it at
    Twilio so billing stops, and clears it from the business's settings. The
    assistant, web chat, data and owners are untouched; the owner can get a
    new number later from Settings. A released number can be bought by anyone,
    so it can't be reliably got back.

    Returns ``{"released_number": <E.164 or null>}`` — null when the business
    had no line (a repeat click is a no-op). Errors: 404 unknown business;
    400 credentials missing; 502 Twilio/Vapi refused (nothing is cleared, so
    the release can be retried).
    """
    biz = (
        await db.execute(select(Business).where(Business.id == business_id).with_for_update())
    ).scalar_one_or_none()
    if biz is None:
        raise HTTPException(status_code=404, detail="Business not found")

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            released = await phone_numbers.release_business_phone(biz, client=client)
    except phone_numbers.PhoneNumbersNotConfiguredError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except phone_numbers.ProviderRefusedError as e:
        log.error(
            "admin.phone.release_failed",
            business_id=str(business_id),
            provider=e.provider,
            status=e.status_code,
            body=e.body,
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e)) from e

    if released:
        # Audit trail: who took a business's phone line away, and when.
        db.add(
            ToolLog(
                business_id=biz.id,
                tool_name="admin_phone_release",
                input_json={"actor_user_id": str(user.id), "actor_email": user.email},
                output_json={"released_number": released},
            )
        )
        log.info(
            "admin.phone.released",
            business_id=str(business_id),
            number=released,
            actor_email=user.email,
        )
    await db.flush()
    return {"released_number": released}
