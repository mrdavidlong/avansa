"""Throwaway, in-memory databases for eval runs and tests.

Every eval run (and every repetition of it) gets its own fresh SQLite database,
so no state leaks between runs and nothing ever touches the dev or prod
Postgres. SQLite lacks a few Postgres types, so they are swapped for
compatible ones right before CREATE TABLE (``_sqlite_compat``). The unit-test
suite (tests/conftest.py) uses the same listener — one source of truth.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.types import JSON, Text
from sqlalchemy.types import Uuid as NativeUuid

from app.models import Base

try:
    from pgvector.sqlalchemy import Vector as _Vector
except ImportError:  # pragma: no cover - pgvector is a hard dependency today
    _Vector = None  # type: ignore[assignment,misc]

SQLITE_MEMORY_URL = "sqlite+aiosqlite:///:memory:"


@event.listens_for(Base.metadata, "before_create")
def _sqlite_compat(target: Any, connection: Any, **_kw: Any) -> None:
    """Swap Postgres-only column types for SQLite equivalents before CREATE TABLE.

    PG_UUID → NativeUuid(native_uuid=False): stored as text, round-trips to uuid.UUID.
    JSONB   → JSON: transparent to the ORM.
    Vector  → Text: embeddings can't be searched on SQLite; pgvector tests are
              marked ``pg`` and the eval harness uses the no-embedding
              knowledge-search path (see evals/harness.py).
    """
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


@asynccontextmanager
async def isolated_session() -> AsyncIterator[AsyncSession]:
    """Yield a session on a brand-new in-memory database with the full schema.

    The database is dropped when the context exits.
    """
    engine = create_async_engine(SQLITE_MEMORY_URL, future=True)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with session_factory() as session:
            yield session
    finally:
        await engine.dispose()
