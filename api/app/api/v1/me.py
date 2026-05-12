"""Current-user endpoint.

The frontend hits ``GET /api/v1/me`` to learn the caller's id, role, home
business, and ``platform_admin`` flag. The flag drives whether the dashboard
renders the business switcher in the sidebar.
"""

from fastapi import APIRouter, Depends

from app.core.auth import AuthUser, get_current_user
from app.schemas import MeRead

router = APIRouter()


@router.get("", response_model=MeRead)
async def get_me(user: AuthUser = Depends(get_current_user)) -> MeRead:
    """Return the authenticated user's profile + impersonation context."""
    return MeRead(
        id=user.id,
        email=user.email,
        role=user.role,
        platform_admin=user.platform_admin,
        home_business_id=user.home_business_id,
        acting_business_id=user.business_id,
    )
