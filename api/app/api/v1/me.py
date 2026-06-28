"""Current-user endpoint.

The frontend hits ``GET /api/v1/me`` to learn the caller's id, role, home
business, and ``platform_admin`` flag. The flag drives whether the dashboard
renders the business switcher in the sidebar.
"""

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Business
from app.schemas import MembershipRead, MeRead

router = APIRouter()


@router.get("", response_model=MeRead)
async def get_me(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MeRead:
    """Return the authenticated user's profile + impersonation context."""
    # Resolve names for the user's memberships so the switcher can label them.
    names = dict(
        (
            await db.execute(
                select(Business.id, Business.name).where(Business.id.in_(user.memberships.keys()))
            )
        ).all()
    )
    memberships = [
        MembershipRead(business_id=bid, business_name=names.get(bid, ""), role=role)
        for bid, role in user.memberships.items()
    ]
    return MeRead(
        id=user.id,
        email=user.email,
        role=user.role,
        platform_admin=user.platform_admin,
        home_business_id=user.home_business_id,
        acting_business_id=user.business_id,
        memberships=memberships,
    )
