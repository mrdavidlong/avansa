"""Platform-admin endpoints.

These routes are restricted to Avansa staff (``platform_admin=True``). They
cross tenant boundaries by design, so non-admins receive ``403`` and every
read is intended to be paired with the per-request audit trail produced by
``get_current_user`` whenever the actor uses
``X-Avansa-Acting-Business-Id`` to act-as a tenant.
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, require_platform_admin
from app.core.database import get_db
from app.models import Business
from app.schemas import BusinessRead, PaginatedBusinesses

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
    stmt = (
        select(Business)
        .order_by(Business.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await db.execute(stmt)).scalars().all()
    return PaginatedBusinesses(
        items=[BusinessRead.model_validate(b) for b in rows],
        total=int(total or 0),
        limit=limit,
        offset=offset,
    )
