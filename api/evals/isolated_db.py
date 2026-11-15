"""Throwaway, in-memory databases for eval runs and tests.

Every eval run (and every repetition of it) gets its own fresh SQLite database,
so no state leaks between runs and nothing ever touches the dev or prod
Postgres. SQLite lacks a few Postgres types, so they are swapped for
compatible ones when this module is imported (``_register_sqlite_variants``).
The unit-test suite (tests/conftest.py) imports it too — one source of truth.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.types import JSON, DateTime, String, Text, TypeDecorator, TypeEngine
from sqlalchemy.types import Uuid as NativeUuid

from app.models import Base

try:
    from pgvector.sqlalchemy import Vector as _Vector
except ImportError:  # pragma: no cover - pgvector is a hard dependency today
    _Vector = None  # type: ignore[assignment,misc]

SQLITE_MEMORY_URL = "sqlite+aiosqlite:///:memory:"


class DashedUuid(TypeDecorator[uuid.UUID]):
    """UUIDs stored as canonical dashed strings, so raw SQL sees what Postgres sees.

    SQLAlchemy's non-native Uuid stores 32 hex chars without dashes. ORM
    queries don't care, but hand-written SQL that binds ``str(uuid)`` — e.g.
    search_knowledge's ``WHERE ks.business_id = :business_id`` — silently
    matched nothing on SQLite, so evals ran with an "empty" knowledge base.
    """

    impl = String(36)
    cache_ok = True

    def process_bind_param(self, value: uuid.UUID | str | None, dialect: Any) -> str | None:
        return None if value is None else str(uuid.UUID(str(value)))

    def process_result_value(self, value: str | None, dialect: Any) -> uuid.UUID | None:
        return None if value is None else uuid.UUID(value)


class UtcDateTime(TypeDecorator[datetime]):
    """A timezone-aware DateTime for SQLite, matching Postgres ``timestamptz``.

    SQLite has no timezone type: SQLAlchemy writes the wall-clock value and
    reads back a *naive* datetime. Code that then calls ``astimezone()`` treats
    that naive value as the machine's local time — e.g. a 10:00 AM Pacific
    booking stored as 17:00 UTC reads back as "5:00 PM" on a Pacific laptop.
    Postgres returns aware UTC values, so this makes SQLite behave the same:
    store in UTC, return aware UTC.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None or value.tzinfo is None:
            return value  # naive values are already UTC by convention
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _sqlite_variant(column_type: TypeEngine[Any]) -> TypeEngine[Any] | None:
    """The SQLite stand-in for a Postgres-only column type, or None if it needs none.

    PG_UUID → DashedUuid: stored as dashed text (like Postgres renders it), round-trips to uuid.UUID.
    JSONB   → JSON: transparent to the ORM.
    DateTime(timezone=True) → UtcDateTime: aware UTC in and out, like timestamptz.
    Vector  → Text: embeddings can't be searched on SQLite; pgvector tests are
              marked ``pg`` and the eval harness uses the no-embedding
              knowledge-search path (see evals/harness.py).
    """
    if isinstance(column_type, PG_UUID | NativeUuid):
        return DashedUuid()
    if isinstance(column_type, JSONB):
        return JSON()
    if isinstance(column_type, DateTime) and column_type.timezone:
        return UtcDateTime()
    if _Vector is not None and isinstance(column_type, _Vector):
        return Text()
    return None


def _register_sqlite_variants() -> None:
    """Give every Postgres-only column a SQLite variant, once, at import time.

    Why at import and not at CREATE TABLE: SQLAlchemy reads a column's type
    when the mappers are first configured, which building any model object
    triggers. A swap made later (at the first ``create_all``) reached CREATE
    TABLE and inserts, but queries kept binding with the old type, so a test
    that built a model before any database existed made every later lookup by
    UUID silently match nothing. Importing this module comes before any model
    is built (tests/conftest.py and the eval harness import it at the top).

    Why a variant instead of replacing the type: the column keeps its real
    Postgres type on Postgres, so ``pg``-marked tests in the same run still
    talk to Postgres with native UUIDs, JSONB and timestamptz.
    """
    for table in Base.metadata.tables.values():
        for column in table.columns:
            stand_in = _sqlite_variant(column.type)
            if stand_in is not None:
                column.type = column.type.with_variant(stand_in, "sqlite")


_register_sqlite_variants()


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
