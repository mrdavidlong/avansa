"""Async SQLAlchemy engine + session factory."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings

# Engine — one per process. `pool_pre_ping=True` survives Postgres restarts/idle drops.
engine = create_async_engine(
    str(settings.database_url),
    echo=settings.debug,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
)

# SQLAlchemy hard-codes a 300-char cap on the bound-parameter/row values it echoes
# (sqlalchemy.sql.util._repr_base.trunc), so long values like a full assistant
# message print as "... (N characters truncated) ...". There's no engine-level knob
# for this, so when SQL echo is on (debug) we relax the truncator to log full values.
if settings.debug:
    from sqlalchemy.sql import util as _sa_sql_util

    def _no_truncate(self: object, value: object) -> str:
        return repr(value)

    _sa_sql_util._repr_base.trunc = _no_truncate  # type: ignore[assignment]

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency that yields a transactional session.

    Use as:  `async def endpoint(db: AsyncSession = Depends(get_db)): ...`
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
