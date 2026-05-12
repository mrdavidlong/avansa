"""Postgres-only: verify the EXCLUDE constraint rejects same-provider overlap.

Runs when TEST_DATABASE_URL is set to a Postgres async URL (asyncpg) that
has migrations applied. Otherwise skipped.

Apply migrations first:

    DATABASE_URL=postgresql+asyncpg://... uv run alembic upgrade head
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Booking, Business, Provider

pytestmark = [pytest.mark.asyncio, pytest.mark.pg]


@pytest_asyncio.fixture
async def pg_session():
    db_url = os.environ.get("TEST_DATABASE_URL")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL not set; skipping Postgres-only test")
    engine = create_async_engine(db_url, future=True)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as s:
            yield s
            await s.rollback()
    finally:
        await engine.dispose()


async def test_db_exclude_rejects_same_provider_overlap(pg_session):
    biz_id = uuid.uuid4()
    prov_id = uuid.uuid4()
    pg_session.add(
        Business(id=biz_id, name="pgtest", timezone="UTC", vertical="hvac", plan="pilot")
    )
    pg_session.add(Provider(id=prov_id, business_id=biz_id, name="P"))
    await pg_session.flush()

    start = datetime.now(tz=timezone.utc) + timedelta(days=30)
    end = start + timedelta(hours=1)

    pg_session.add(
        Booking(
            id=uuid.uuid4(),
            business_id=biz_id,
            provider_id=prov_id,
            start_time=start,
            end_time=end,
            status="scheduled",
            sync_status="synced",
            external_system="native",
        )
    )
    await pg_session.flush()

    # Same provider, same window → must violate the EXCLUDE constraint.
    pg_session.add(
        Booking(
            id=uuid.uuid4(),
            business_id=biz_id,
            provider_id=prov_id,
            start_time=start + timedelta(minutes=15),
            end_time=end + timedelta(minutes=15),
            status="scheduled",
            sync_status="synced",
            external_system="native",
        )
    )
    with pytest.raises(IntegrityError):
        await pg_session.flush()


async def test_db_exclude_allows_cancelled_overlap(pg_session):
    """Cancelled rows are excluded from the constraint — overlap with one is OK."""
    biz_id = uuid.uuid4()
    prov_id = uuid.uuid4()
    pg_session.add(
        Business(id=biz_id, name="pgtest", timezone="UTC", vertical="hvac", plan="pilot")
    )
    pg_session.add(Provider(id=prov_id, business_id=biz_id, name="P"))
    await pg_session.flush()

    start = datetime.now(tz=timezone.utc) + timedelta(days=30)
    end = start + timedelta(hours=1)

    pg_session.add(
        Booking(
            id=uuid.uuid4(),
            business_id=biz_id,
            provider_id=prov_id,
            start_time=start,
            end_time=end,
            status="cancelled",  # excluded from constraint
            sync_status="synced",
            external_system="native",
        )
    )
    await pg_session.flush()

    pg_session.add(
        Booking(
            id=uuid.uuid4(),
            business_id=biz_id,
            provider_id=prov_id,
            start_time=start,
            end_time=end,
            status="scheduled",
            sync_status="synced",
            external_system="native",
        )
    )
    await pg_session.flush()  # must not raise
