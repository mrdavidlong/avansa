"""Test fixtures.

For unit tests we run against an ephemeral SQLite-async database — fast and
hermetic. Tests that need pgvector or PG-specific behavior should be marked
``@pytest.mark.pg`` and run against a real Postgres in CI.

Note: SQLite doesn't support JSONB, gen_random_uuid(), or pgvector. We patch
around that in a `before_create` event listener:
  - JSONB → JSON (transparent to the ORM)
  - Vector → Text (embedding tests are skipped in this suite; the column exists
    but stores nothing useful — that's intentional)
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.types import JSON, Text, Uuid as NativeUuid

from app.models import Base

try:
    from pgvector.sqlalchemy import Vector as _Vector
except ImportError:
    _Vector = None  # type: ignore[assignment,misc]


# Swap PG-only column types to SQLite-compatible equivalents before CREATE TABLE.
# PG_UUID  → NativeUuid(native_uuid=False)  stores as string; round-trips to uuid.UUID
# JSONB    → JSON                            transparent to the ORM
# Vector   → Text                            embedding tests are @pytest.mark.pg only
@event.listens_for(Base.metadata, "before_create")
def _sqlite_compat(target, connection, **kw):  # noqa: ANN001
    if connection.dialect.name != "sqlite":
        return
    for table in target.tables.values():
        for col in table.columns:
            if isinstance(col.type, PG_UUID):
                col.type = NativeUuid(native_uuid=False)
            elif isinstance(col.type, JSONB):
                col.type = JSON()
            elif _Vector is not None and isinstance(col.type, _Vector):
                col.type = Text()


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with eng.begin() as conn:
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


@pytest.fixture(autouse=True)
def _no_live_sentiment_calls(monkeypatch) -> None:
    """Make sentiment scoring a no-op unless a test explicitly stubs it.

    ``GET /conversations/{id}`` scores sentiment lazily, so without this any
    endpoint test that opens a conversation would make a real LLM call — slow,
    non-deterministic, and billable. Returning None is the module's own
    "nothing to record" path, so callers behave exactly as they do when the
    transcript is empty.

    Tests that exercise the scoring logic override this with their own stub;
    monkeypatch in the test body wins over an autouse fixture.
    """
    from app.agents import sentiment as sentiment_mod

    async def _no_call(_db, _conversation_id):
        return None

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _no_call)
