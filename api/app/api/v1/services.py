"""Service catalog CRUD endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import ServiceCatalogItem
from app.schemas import (
    ServiceCatalogItemCreate,
    ServiceCatalogItemRead,
    ServiceCatalogItemUpdate,
)

router = APIRouter()


@router.get("", response_model=list[ServiceCatalogItemRead])
async def list_services(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ServiceCatalogItem]:
    result = await db.execute(
        select(ServiceCatalogItem)
        .where(ServiceCatalogItem.business_id == user.business_id)
        .order_by(ServiceCatalogItem.name)
    )
    return list(result.scalars().all())


@router.post("", response_model=ServiceCatalogItemRead, status_code=status.HTTP_201_CREATED)
async def create_service(
    payload: ServiceCatalogItemCreate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ServiceCatalogItem:
    item = ServiceCatalogItem(
        business_id=user.business_id,
        name=payload.name,
        duration_min=payload.duration_min,
        price_range_min=payload.price_range_min,
        price_range_max=payload.price_range_max,
        price_note=payload.price_note,
        required_skills_json=payload.required_skills_json,
    )
    db.add(item)
    await db.flush()
    await db.refresh(item)
    return item


@router.patch("/{service_id}", response_model=ServiceCatalogItemRead)
async def update_service(
    service_id: UUID,
    payload: ServiceCatalogItemUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ServiceCatalogItem:
    item = await db.get(ServiceCatalogItem, service_id)
    if item is None or item.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(item, field, value)
    await db.flush()
    await db.refresh(item)
    return item


@router.delete("/{service_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_service(
    service_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    item = await db.get(ServiceCatalogItem, service_id)
    if item is None or item.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service not found")
    await db.delete(item)
    await db.flush()
