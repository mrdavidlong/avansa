"""Provider listing and availability management."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Provider, ProviderAvailability
from app.schemas import (
    ProviderAvailabilityRead,
    ProviderAvailabilityUpdate,
    ProviderWithAvailability,
)

router = APIRouter()


@router.get("", response_model=list[ProviderWithAvailability])
async def list_providers(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    providers_result = await db.execute(
        select(Provider)
        .where(Provider.business_id == user.business_id)
        .order_by(Provider.name)
    )
    providers = list(providers_result.scalars().all())

    if not providers:
        return []

    provider_ids = [p.id for p in providers]
    avail_result = await db.execute(
        select(ProviderAvailability)
        .where(ProviderAvailability.provider_id.in_(provider_ids))
        .order_by(ProviderAvailability.weekday)
    )
    all_avail = list(avail_result.scalars().all())

    avail_by_provider: dict[UUID, list[ProviderAvailability]] = {}
    for slot in all_avail:
        avail_by_provider.setdefault(slot.provider_id, []).append(slot)

    return [
        {
            "id": p.id,
            "business_id": p.business_id,
            "name": p.name,
            "availability": avail_by_provider.get(p.id, []),
        }
        for p in providers
    ]


@router.put("/{provider_id}/availability", response_model=list[ProviderAvailabilityRead])
async def replace_provider_availability(
    provider_id: UUID,
    payload: ProviderAvailabilityUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ProviderAvailability]:
    provider = await db.get(Provider, provider_id)
    if provider is None or provider.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider not found")

    await db.execute(
        delete(ProviderAvailability).where(ProviderAvailability.provider_id == provider_id)
    )

    for slot in payload.slots:
        db.add(
            ProviderAvailability(
                provider_id=provider_id,
                weekday=slot.weekday,
                start_time=slot.start_time,
                end_time=slot.end_time,
            )
        )
    await db.flush()

    result = await db.execute(
        select(ProviderAvailability)
        .where(ProviderAvailability.provider_id == provider_id)
        .order_by(ProviderAvailability.weekday)
    )
    return list(result.scalars().all())
