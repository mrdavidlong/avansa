"""Availability endpoint: bookable slots for a service in a date range.

Routes through the booking adapter selected for the business.
"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.booking import AvailabilityRequest, get_booking_adapter
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.schemas import SlotRead

router = APIRouter()


@router.get("", response_model=list[SlotRead])
async def list_availability(
    service_id: UUID = Query(..., description="Service to check availability for"),
    date_from: datetime = Query(..., description="Window start (inclusive), tz-aware"),
    date_to: datetime = Query(..., description="Window end (exclusive), tz-aware"),
    provider_id: UUID | None = Query(None, description="Optional provider filter"),
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[SlotRead]:
    if date_to <= date_from:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="date_to must be after date_from",
        )

    adapter = await get_booking_adapter(db, user.business_id)
    slots = await adapter.get_availability(
        AvailabilityRequest(
            business_id=user.business_id,
            service_id=service_id,
            date_from=date_from,
            date_to=date_to,
            provider_id=provider_id,
        )
    )
    return [
        SlotRead(
            start_time=s.start_time,
            end_time=s.end_time,
            provider_id=s.provider_id,
            provider_name=s.provider_name,
        )
        for s in slots
    ]
