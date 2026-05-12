"""Business profile endpoints."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Business
from app.schemas import BusinessRead, BusinessUpdate

router = APIRouter()


@router.get("", response_model=BusinessRead)
async def get_business(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Business:
    """Get the current user's business profile."""
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    return business


@router.patch("", response_model=BusinessRead)
async def update_business(
    payload: BusinessUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Business:
    """Update the current user's business profile."""
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(business, field, value)
    await db.flush()
    await db.refresh(business)
    return business
