"""Test fixtures.

For unit tests we run against an ephemeral SQLite-async database — fast and
hermetic. Tests that need pgvector or PG-specific behavior should be marked
``@pytest.mark.pg`` and run against a real Postgres in CI.

Note: SQLite doesn't support JSONB, gen_random_uuid(), or pgvector. We patch
around that by using JSON instead of JSONB in tests via a metadata reflection
hook, and we generate UUIDs in Python.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import JSON

from app.models import Base


# Make JSONB columns store as JSON when running on SQLite.
@event.listens_for(Base.metadata, "before_create")
def _swap_jsonb_for_json(target, connection, **kw):  # noqa: ANN001
    if connection.dialect.name == "sqlite":
        for table in target.tables.values():
            for col in table.columns:
                if isinstance(col.type, JSONB):
                    col.type = JSON()


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with eng.begin() as conn:
        # Drop pgvector column so SQLite doesn't choke on Vector(1536).
        # Tests that need embeddings should run against real PG.
        from app.models import KnowledgeChunk  # noqa: PLC0415

        if "embedding" in KnowledgeChunk.__table__.columns:
            KnowledgeChunk.__table__.columns.remove(
                KnowledgeChunk.__table__.columns["embedding"]
            )
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest_asyncio.fixture
async def db(engine) -> AsyncIterator[AsyncSession]:
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as session:
        yield session


@pytest.fixture
def business_id() -> uuid.UUID:
    return uuid.UUID("22222222-2222-2222-2222-222222222222")
