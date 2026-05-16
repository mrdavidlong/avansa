"""Booking endpoints.

Routes the create / reschedule / cancel calls through the BookingAdapter
selected for the business (default: native). Adapter lookup is per-request:
`businesses.settings_json.booking_adapter` decides which implementation
runs.
"""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.adapters.booking import (
    BookingPayload,
    OverlapError,
    ReschedulePayload,
    get_booking_adapter,
)
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Booking
from app.schemas import BookingCreate, BookingRead, BookingReschedule, BookingUpdate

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
    stmt = (
        stmt.options(
            selectinload(Booking.customer),
            selectinload(Booking.service),
            selectinload(Booking.provider),
        )
        .order_by(Booking.start_time.asc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.post("", response_model=BookingRead, status_code=status.HTTP_201_CREATED)
async def create_booking(
    payload: BookingCreate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking:
    if payload.service_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="service_id is required to create a booking",
        )

    adapter = await get_booking_adapter(db, user.business_id)
    try:
        result = await adapter.create_booking(
            BookingPayload(
                business_id=user.business_id,
                service_id=payload.service_id,
                provider_id=payload.provider_id,
                customer_id=payload.customer_id,
                lead_id=payload.lead_id,
                start_time=payload.start_time,
                end_time=payload.end_time,
            )
        )
    except OverlapError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e

    stmt = (
        select(Booking)
        .where(Booking.id == result.booking_id)
        .options(
            selectinload(Booking.customer),
            selectinload(Booking.service),
            selectinload(Booking.provider),
        )
    )
    booking = (await db.execute(stmt)).scalar_one_or_none()
    if booking is None:  # pragma: no cover — adapter just persisted it
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Booking not found after create",
        )
    return booking


@router.get("/{booking_id}", response_model=BookingRead)
async def get_booking(
    booking_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking:
    stmt = (
        select(Booking)
        .where(Booking.id == booking_id)
        .options(
            selectinload(Booking.customer),
            selectinload(Booking.service),
            selectinload(Booking.provider),
        )
    )
    booking = (await db.execute(stmt)).scalar_one_or_none()
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
    return booking


@router.patch("/{booking_id}", response_model=BookingRead)
async def update_booking(
    booking_id: UUID,
    payload: BookingUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking:
    booking = (await db.execute(select(Booking).where(Booking.id == booking_id))).scalar_one_or_none()
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")

    if (payload.start_time or payload.end_time) and booking.provider_id is not None:
        new_start = payload.start_time or booking.start_time
        new_end = payload.end_time or booking.end_time
        conflict = (await db.execute(
            select(Booking.id).where(
                Booking.id != booking_id,
                Booking.provider_id == booking.provider_id,
                Booking.business_id == user.business_id,
                Booking.status == "scheduled",
                Booking.start_time < new_end + timedelta(minutes=20),
                Booking.end_time > new_start - timedelta(minutes=20),
            )
        )).scalar_one_or_none()
        if conflict:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="That time slot overlaps an existing booking. Please choose a different time.",
            )

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(booking, field, value)
    await db.flush()
    result = (await db.execute(
        select(Booking)
        .where(Booking.id == booking_id)
        .options(
            selectinload(Booking.customer),
            selectinload(Booking.service),
            selectinload(Booking.provider),
        )
    )).scalar_one()
    return result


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

    adapter = await get_booking_adapter(db, user.business_id)
    try:
        await adapter.reschedule_booking(
            booking_id,
            ReschedulePayload(
                start_time=payload.start_time,
                end_time=payload.end_time,
                reason=payload.reason,
            ),
        )
    except OverlapError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except LookupError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e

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

    adapter = await get_booking_adapter(db, user.business_id)
    try:
        await adapter.cancel_booking(booking_id)
    except LookupError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e

    await db.refresh(booking)
    return booking
