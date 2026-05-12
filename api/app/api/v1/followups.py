"""Follow-up endpoints.

Follow-ups are the proactive outreach Avansa does on behalf of the business:
- Missed-call recovery (highest ROI)
- Quote follow-up (24h after quote, 3-day, 7-day nudges)
- Appointment reminders (24h before)
- Review requests (24h after completed booking)

Owners can preview / approve / dismiss queued follow-ups from the dashboard.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Followup
from app.schemas import FollowupRead

router = APIRouter()


@router.get("", response_model=list[FollowupRead])
async def list_followups(
    status_filter: str | None = Query(default=None, alias="status"),
    due_before: datetime | None = Query(default=None),
    limit: int = Query(default=50, le=200),
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[Followup]:
    """List follow-ups for the current business.

    Defaults to all statuses; pass ?status=pending to see only the queue.
    """
    stmt = (
        select(Followup)
        .where(Followup.business_id == user.business_id)
        .order_by(Followup.due_at.asc())
        .limit(limit)
    )
    if status_filter:
        stmt = stmt.where(Followup.status == status_filter)
    if due_before:
        stmt = stmt.where(Followup.due_at <= due_before)
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.get("/{followup_id}", response_model=FollowupRead)
async def get_followup(
    followup_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Followup:
    followup = await db.get(Followup, followup_id)
    if not followup or followup.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Follow-up not found")
    return followup


@router.post("/{followup_id}/approve", response_model=FollowupRead)
async def approve_followup(
    followup_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Followup:
    """Mark a follow-up as approved by the owner — worker will send on schedule."""
    followup = await db.get(Followup, followup_id)
    if not followup or followup.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Follow-up not found")
    followup.status = "approved"
    await db.flush()
    await db.refresh(followup)
    return followup


@router.post("/{followup_id}/dismiss", response_model=FollowupRead)
async def dismiss_followup(
    followup_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Followup:
    """Cancel a queued follow-up. Cannot be undone."""
    followup = await db.get(Followup, followup_id)
    if not followup or followup.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Follow-up not found")
    followup.status = "dismissed"
    await db.flush()
    await db.refresh(followup)
    return followup


@router.post("/{followup_id}/mark-sent", response_model=FollowupRead)
async def mark_followup_sent(
    followup_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Followup:
    """Manually mark a follow-up as sent.

    Normally the background worker sets this after delivery; this exists for
    cases where the owner sends the message themselves and wants to clear it
    from the queue.
    """
    followup = await db.get(Followup, followup_id)
    if not followup or followup.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Follow-up not found")
    followup.status = "sent"
    followup.sent_at = datetime.now(timezone.utc)
    await db.flush()
    await db.refresh(followup)
    return followup
