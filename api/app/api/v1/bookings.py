"""Booking endpoints.

Routes the create / reschedule / cancel calls through the BookingAdapter
selected for the business (default: native). Adapter lookup is per-request:
`businesses.settings_json.booking_adapter` decides which implementation
runs.
"""

from datetime import datetime, timezone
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
from app.adapters.booking.google_calendar import GoogleCalendarAdapter
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Booking
from app.schemas import BookingCreate, BookingRead, BookingReschedule, BookingUpdate
from app.services.booking_notifications import (
    text_customer_booking_cancelled,
    text_customer_booking_moved,
)
from app.services.lead_outcomes import complete_lead_for_booking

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
            selectinload(Booking.business),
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
            selectinload(Booking.business),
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
            selectinload(Booking.business),
            selectinload(Booking.customer),
            selectinload(Booking.service),
            selectinload(Booking.provider),
        )
    )
    booking = (await db.execute(stmt)).scalar_one_or_none()
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
    return booking


async def _with_moved_text(db: AsyncSession, booking: Booking, old_start: datetime) -> BookingRead:
    """Text the customer about an owner's move and return the booking with the outcome.

    Both move paths (PATCH with new times, POST /reschedule) end here, so every
    dashboard surface tells the customer. The send result rides back on
    `customer_text_status` so the owner sees whether the customer was told.
    """
    text_status = await text_customer_booking_moved(db, booking, old_start)
    return BookingRead.model_validate(booking).model_copy(
        update={"customer_text_status": text_status}
    )


async def _with_cancelled_text(db: AsyncSession, booking_id: UUID, was_cancelled: bool) -> BookingRead:
    """Text the customer about an owner's cancellation and return the booking with the outcome.

    Both cancel paths (PATCH status=cancelled, POST /cancel) end here, so the
    owner sees on `customer_text_status` whether the customer was told.
    """
    cancelled = (await db.execute(
        select(Booking)
        .where(Booking.id == booking_id)
        .options(selectinload(Booking.business), selectinload(Booking.customer), selectinload(Booking.service), selectinload(Booking.provider))
    )).scalar_one()
    text_status = await text_customer_booking_cancelled(db, cancelled, was_cancelled)
    return BookingRead.model_validate(cancelled).model_copy(
        update={"customer_text_status": text_status}
    )


@router.patch("/{booking_id}", response_model=BookingRead)
async def update_booking(
    booking_id: UUID,
    payload: BookingUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking | BookingRead:
    booking = (await db.execute(select(Booking).where(Booking.id == booking_id))).scalar_one_or_none()
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")

    adapter = await get_booking_adapter(db, user.business_id)

    # Cancellation — route through adapter so GCal event is deleted.
    if payload.status == "cancelled":
        was_cancelled = booking.status == "cancelled"
        try:
            await adapter.cancel_booking(booking_id)
        except LookupError as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
        await db.refresh(booking)
        return await _with_cancelled_text(db, booking_id, was_cancelled)

    # Time change — route through adapter so GCal event is patched.
    if payload.start_time or payload.end_time:
        old_start = booking.start_time
        new_start = payload.start_time or booking.start_time
        duration = booking.end_time - booking.start_time
        new_end = payload.end_time or (new_start + duration)
        try:
            await adapter.reschedule_booking(
                booking_id,
                ReschedulePayload(start_time=new_start, end_time=new_end),
            )
        except OverlapError as e:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
        except LookupError as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
        # Apply any remaining non-time fields (e.g. status=completed alongside a time edit).
        remaining = {k: v for k, v in payload.model_dump(exclude_unset=True).items()
                     if k not in ("start_time", "end_time")}
        if remaining:
            await db.refresh(booking)
            for field, value in remaining.items():
                setattr(booking, field, value)
            await db.flush()
            if remaining.get("status") == "completed":
                await complete_lead_for_booking(db, booking)
        moved = (await db.execute(
            select(Booking)
            .where(Booking.id == booking_id)
            .options(selectinload(Booking.business), selectinload(Booking.customer), selectinload(Booking.service), selectinload(Booking.provider))
        )).scalar_one()
        return await _with_moved_text(db, moved, old_start)

    # Other field updates (status=completed/no_show, owner_approved_at, etc.) — direct DB.
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(booking, field, value)
    await db.flush()
    if payload.status == "completed":
        # The job's done: its lead is Completed too (Contacts M3).
        await complete_lead_for_booking(db, booking)
    return (await db.execute(
        select(Booking)
        .where(Booking.id == booking_id)
        .options(selectinload(Booking.business), selectinload(Booking.customer), selectinload(Booking.service), selectinload(Booking.provider))
    )).scalar_one()


@router.post("/{booking_id}/reschedule", response_model=BookingRead)
async def reschedule_booking(
    booking_id: UUID,
    payload: BookingReschedule,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BookingRead:
    booking = await db.get(Booking, booking_id)
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
    old_start = booking.start_time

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

    # Re-query with relationships eagerly loaded — `db.refresh` would reload
    # the row but not the related Business/Customer/etc., leaving the response
    # schema's nested fields (including business_timezone) as None.
    moved = (await db.execute(
        select(Booking)
        .where(Booking.id == booking_id)
        .options(
            selectinload(Booking.business),
            selectinload(Booking.customer),
            selectinload(Booking.service),
            selectinload(Booking.provider),
        )
    )).scalar_one()
    return await _with_moved_text(db, moved, old_start)


@router.post("/{booking_id}/resync", response_model=BookingRead)
async def resync_booking(
    booking_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Booking:
    """Retry syncing an errored booking to Google Calendar.

    Only valid when Google Calendar is connected — a booking errors and
    auto-disconnects the integration on a dead token, so the owner reconnects in
    Settings first, then retries here. Returns 409 if still not connected.
    """
    booking = await db.get(Booking, booking_id)
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")

    # Never push a cancelled booking to the calendar — its event was (or should
    # be) deleted, and re-creating one would resurrect a cancelled appointment.
    if booking.status == "cancelled":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Can't sync a cancelled booking.",
        )

    adapter = await get_booking_adapter(db, user.business_id)
    if not isinstance(adapter, GoogleCalendarAdapter):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Google Calendar isn't connected. Reconnect it in Settings, then retry.",
        )

    try:
        await adapter.resync_booking(booking_id)
    except LookupError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e

    return (await db.execute(
        select(Booking)
        .where(Booking.id == booking_id)
        .options(
            selectinload(Booking.business),
            selectinload(Booking.customer),
            selectinload(Booking.service),
            selectinload(Booking.provider),
        )
    )).scalar_one()


@router.post("/{booking_id}/cancel", response_model=BookingRead)
async def cancel_booking(
    booking_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BookingRead:
    booking = await db.get(Booking, booking_id)
    if booking is None or booking.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")

    was_cancelled = booking.status == "cancelled"

    adapter = await get_booking_adapter(db, user.business_id)
    try:
        await adapter.cancel_booking(booking_id)
    except LookupError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e

    return await _with_cancelled_text(db, booking_id, was_cancelled)
