"""Booking endpoints.

V1 only persists bookings locally. The GoogleCalendarAdapter is a separate
service that the create/reschedule/cancel handlers will call before committing.
For now the calendar call is a TODO inside each handler.
"""

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Booking
from app.schemas import BookingCreate, BookingRead, BookingReschedule

router = APIRouter()


@router.get("", response_model=list[BookingRead])
async def list_bookings(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    upcoming_only: bool = True,
    limit: int = 100,
) -> list[Booking]:
    stmt = select(Booking).where(Booking.business_id == user.business_id)
    if upcoming_only:
        stmt = stmt.where(Booking.start_time >= datetime.now(tz=timezone.utc))
    stmt = stmt.order_by(Booking.start_time.asc()).limit(limit)
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.post("", response_model=BookingRead, status_code=status.HTTP_201_CREATED)
async def create_booking(
    payload: BookingCreate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking:
    # TODO: call GoogleCalendarAdapter.create_booking() before persisting; store external_booking_id.
    booking = Booking(
        business_id=user.business_id,
        **payload.model_dump(exclude_unset=False),
    )
    db.add(booking)
    await db.flush()
    await db.refresh(booking)
    return booking


@router.get("/{booking_id}", response_model=BookingRead)
async def get_booking(
    booking_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking:
    booking = await db.get(Booking, booking_id)
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
    return booking


@router.post("/{booking_id}/reschedule", response_model=BookingRead)
async def reschedule_booking(
    booking_id: UUID,
    payload: BookingReschedule,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking:
    booking = await db.get(Booking, booking_id)
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
    # TODO: call GoogleCalendarAdapter.reschedule_booking(external_booking_id, ...).
    booking.start_time = payload.start_time
    booking.end_time = payload.end_time
    booking.status = "rescheduled"
    await db.flush()
    await db.refresh(booking)
    return booking


@router.post("/{booking_id}/cancel", response_model=BookingRead)
async def cancel_booking(
    booking_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking:
    booking = await db.get(Booking, booking_id)
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
    # TODO: call GoogleCalendarAdapter.cancel_booking(external_booking_id).
    booking.status = "cancelled"
    await db.flush()
    await db.refresh(booking)
    return booking
