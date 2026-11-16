"""Email campaign endpoints (Contacts M6). Owner only, every one.

- GET  /campaigns                 the business's campaigns, newest first
- GET  /campaigns/settings        mailing address, pause state, whether email is set up
- PUT  /campaigns/settings        save the mailing address
- POST /campaigns/preview         who the filters would reach, and who's left out
- POST /campaigns/draft           the AI drafts a subject and message from a goal
- POST /campaigns                 create and start sending
- GET  /campaigns/{id}            one campaign with its counts
- POST /campaigns/{id}/pause      stop sending
- POST /campaigns/{id}/resume     start again (also clears a complaint pause)
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.campaign_copy import CampaignCopy, CampaignCopyError, draft_campaign_copy
from app.core.auth import AuthUser, require_owner
from app.core.database import get_db
from app.models import Business, Campaign
from app.services.campaigns import (
    CampaignError,
    CampaignFilters,
    create_campaign,
    mailing_address,
    paused_reason,
    resume_campaigns,
    select_recipients,
    set_mailing_address,
)
from app.services.customer_email import customer_email_enabled

router = APIRouter()


class CampaignFiltersIn(BaseModel):
    """Which contacts to email (all optional; none means every contact with an email)."""

    stage: Literal["contacted", "lead", "booked", "quoted", "completed", "lost"] | None = None
    customers_only: bool = False
    lost_reason: (
        Literal[
            "price",
            "competitor",
            "estimate_only",
            "decided_not_to",
            "no_response",
            "out_of_scope",
            "other",
        ]
        | None
    ) = None
    no_job_in_days: int | None = Field(
        default=None, ge=1, le=3650
    )  # last job longer ago than this, or never
    source: Literal["conversation", "import", "owner"] | None = None

    def to_filters(self) -> CampaignFilters:
        return CampaignFilters(**self.model_dump())


class CampaignPreviewRead(BaseModel):
    """Who a campaign would reach."""

    will_send: int  # emails that would go out
    matching: int  # contacts matching the filters
    no_email: int
    unsubscribed: int
    recently_emailed: int  # got a campaign email in the last 7 days


class CampaignDraftIn(BaseModel):
    goal: str = Field(min_length=3, max_length=500)  # the owner's one-line goal


class CampaignIn(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=5000)
    filters: CampaignFiltersIn = Field(default_factory=CampaignFiltersIn)


class CampaignRead(BaseModel):
    """A campaign and how far it got."""

    id: UUID
    subject: str
    body: str
    filters_json: dict
    status: str  # sending | sent | paused
    paused_reason: str | None
    recipients_count: int
    sent_count: int
    skipped_count: (
        int  # left out at creation or at send time (unsubscribed, emailed this week, errors)
    )
    bounce_count: int
    complaint_count: int
    created_by_email: str
    created_at: datetime
    finished_at: datetime | None

    model_config = {"from_attributes": True}


class CampaignSettingsRead(BaseModel):
    email_ready: bool  # customer email is set up (docs/OPERATIONS.md §9)
    mailing_address: str | None  # goes in every footer; required to send
    paused_reason: str | None  # why campaigns are paused (too many spam complaints), if they are


class CampaignSettingsIn(BaseModel):
    mailing_address: str = Field(min_length=5, max_length=300)


async def _business(db: AsyncSession, user: AuthUser) -> Business:
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    return business


async def _owned_campaign(db: AsyncSession, user: AuthUser, campaign_id: UUID) -> Campaign:
    campaign = await db.get(Campaign, campaign_id)
    if campaign is None or campaign.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Campaign not found")
    return campaign


def _settings(business: Business) -> CampaignSettingsRead:
    return CampaignSettingsRead(
        email_ready=customer_email_enabled(),
        mailing_address=mailing_address(business),
        paused_reason=paused_reason(business),
    )


@router.get("", response_model=list[CampaignRead])
async def list_campaigns(
    user: AuthUser = Depends(require_owner), db: AsyncSession = Depends(get_db)
) -> list[Campaign]:
    """The business's campaigns, newest first."""
    return list(
        (
            await db.execute(
                select(Campaign)
                .where(Campaign.business_id == user.business_id)
                .order_by(Campaign.created_at.desc())
            )
        ).scalars()
    )


@router.get("/settings", response_model=CampaignSettingsRead)
async def get_campaign_settings(
    user: AuthUser = Depends(require_owner), db: AsyncSession = Depends(get_db)
) -> CampaignSettingsRead:
    """Whether campaigns can be sent, and the mailing address used in footers."""
    return _settings(await _business(db, user))


@router.put("/settings", response_model=CampaignSettingsRead)
async def update_campaign_settings(
    payload: CampaignSettingsIn,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> CampaignSettingsRead:
    """Save the mailing address (a street address, USPS PO box or private mailbox)."""
    business = await _business(db, user)
    set_mailing_address(business, payload.mailing_address)
    await db.flush()
    return _settings(business)


@router.post("/preview", response_model=CampaignPreviewRead)
async def preview_campaign(
    payload: CampaignFiltersIn,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> CampaignPreviewRead:
    """How many emails these filters would send, and who's left out and why."""
    selection = await select_recipients(
        db, user.business_id, payload.to_filters(), datetime.now(UTC)
    )
    return CampaignPreviewRead(
        will_send=len(selection.recipients),
        matching=selection.matching,
        no_email=selection.no_email,
        unsubscribed=selection.unsubscribed,
        recently_emailed=selection.recently_emailed,
    )


@router.post("/draft", response_model=CampaignCopy)
async def draft_campaign(
    payload: CampaignDraftIn,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> CampaignCopy:
    """The AI drafts a subject and message from the owner's goal; nothing is saved or sent.

    Raises:
        HTTPException 502: the model failed; the owner can write it themselves.
    """
    try:
        return await draft_campaign_copy(await _business(db, user), payload.goal)
    except CampaignCopyError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The AI couldn't draft it. Try again or write it yourself.",
        ) from exc


@router.post("", response_model=CampaignRead, status_code=status.HTTP_201_CREATED)
async def start_campaign(
    payload: CampaignIn, user: AuthUser = Depends(require_owner), db: AsyncSession = Depends(get_db)
) -> Campaign:
    """Create the campaign and start sending (within business hours).

    Raises:
        HTTPException 409: email isn't set up, no mailing address, campaigns
            are paused, or nobody matches; the detail says which.
    """
    business = await _business(db, user)
    try:
        return await create_campaign(
            db,
            business,
            user_id=user.id,
            user_email=user.email,
            subject=payload.subject,
            body=payload.body,
            filters=payload.filters.to_filters(),
        )
    except CampaignError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("/{campaign_id}", response_model=CampaignRead)
async def get_campaign(
    campaign_id: UUID, user: AuthUser = Depends(require_owner), db: AsyncSession = Depends(get_db)
) -> Campaign:
    """One campaign with its counts. 404 if it isn't this business's."""
    return await _owned_campaign(db, user, campaign_id)


@router.post("/{campaign_id}/pause", response_model=CampaignRead)
async def pause_campaign(
    campaign_id: UUID, user: AuthUser = Depends(require_owner), db: AsyncSession = Depends(get_db)
) -> Campaign:
    """Stop sending; emails already sent stay sent. Nothing to do for a finished campaign."""
    campaign = await _owned_campaign(db, user, campaign_id)
    if campaign.status == "sending":
        campaign.status, campaign.paused_reason = "paused", f"Paused by {user.email}"
        await db.flush()
    return campaign


@router.post("/{campaign_id}/resume", response_model=CampaignRead)
async def resume_campaign(
    campaign_id: UUID, user: AuthUser = Depends(require_owner), db: AsyncSession = Depends(get_db)
) -> Campaign:
    """Start sending again (within business hours). Also lifts a complaint pause on the business.

    Raises:
        HTTPException 409: the campaign already finished.
    """
    campaign = await _owned_campaign(db, user, campaign_id)
    try:
        await resume_campaigns(db, await _business(db, user), campaign, datetime.now(UTC))
    except CampaignError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return campaign
