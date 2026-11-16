"""Lead endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.summarize import ensure_lead_summary
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Lead
from app.schemas import LeadCreate, LeadRead, LeadUpdate
from app.services.lead_outcomes import LeadOutcomeError, record_lead_outcome

router = APIRouter()


@router.get("", response_model=list[LeadRead])
async def list_leads(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    stage: str | None = None,
    limit: int = 100,
) -> list[Lead]:
    stmt = (
        select(Lead)
        .where(Lead.business_id == user.business_id)
        .options(selectinload(Lead.customer), selectinload(Lead.service))
        .order_by(Lead.created_at.desc())
        .limit(limit)
    )
    if stage:
        stmt = stmt.where(Lead.stage == stage)
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.post("", response_model=LeadRead, status_code=status.HTTP_201_CREATED)
async def create_lead(
    payload: LeadCreate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Lead:
    lead = Lead(
        business_id=user.business_id,
        customer_id=payload.customer_id,
        service_id=payload.service_id,
        stage=payload.stage,
        source=payload.source,
        intake_json=payload.intake_json,
        score=payload.score,
    )
    db.add(lead)
    await db.flush()
    stmt = (
        select(Lead)
        .where(Lead.id == lead.id)
        .options(selectinload(Lead.customer), selectinload(Lead.service))
    )
    result = await db.execute(stmt)
    return result.scalar_one()


@router.get("/{lead_id}", response_model=LeadRead)
async def get_lead(
    lead_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Lead:
    stmt = (
        select(Lead)
        .where(Lead.id == lead_id, Lead.business_id == user.business_id)
        .options(selectinload(Lead.customer), selectinload(Lead.service))
    )
    result = await db.execute(stmt)
    lead = result.scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lead not found")
    # Lazy backfill: existing leads (created before deterministic summarization
    # was wired into create_booking) often have a null summary. On first view,
    # generate one from the transcript so the detail page and any downstream
    # consumer (booking detail) display it. Idempotent + swallows errors.
    await ensure_lead_summary(db, lead)
    return lead


@router.patch("/{lead_id}", response_model=LeadRead)
async def update_lead(
    lead_id: UUID,
    payload: LeadUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Lead:
    stmt = (
        select(Lead)
        .where(Lead.id == lead_id, Lead.business_id == user.business_id)
        .options(selectinload(Lead.customer), selectinload(Lead.service))
    )
    result = await db.execute(stmt)
    lead = result.scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lead not found")
    updates = payload.model_dump(exclude_unset=True)
    stage = updates.pop("stage", None)
    lost_reason = updates.pop("lost_reason", None)
    lost_note = updates.pop("lost_note", None)
    if stage is not None:
        # Outcome taps (Booked / Quoted / Completed / Lost) keep the lead and its
        # bookings consistent and stamp when the stage changed.
        try:
            await record_lead_outcome(db, lead, stage, lost_reason=lost_reason, lost_note=lost_note)
        except LeadOutcomeError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
    for field, value in updates.items():
        setattr(lead, field, value)
    await db.flush()
    stmt = (
        select(Lead)
        .where(Lead.id == lead_id)
        .options(selectinload(Lead.customer), selectinload(Lead.service))
    )
    result = await db.execute(stmt)
    return result.scalar_one()
