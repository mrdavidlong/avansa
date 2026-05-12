"""Alembic environment.

We import app.models so that ``alembic revision --autogenerate`` sees every
declared table. The database URL comes from app.core.config so we have one
source of truth (DATABASE_URL env var).

Alembic uses sync psycopg here even though the app uses asyncpg — migrations
don't need to be async and the sync driver gives better error messages on
schema mismatches.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import get_settings
from app.models import Base  # noqa: F401  — registers all tables on Base.metadata
import app.models  # noqa: F401  — ensures every model class is imported

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Override sqlalchemy.url from settings so we don't keep secrets in alembic.ini.
settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.sync_database_url)

target_metadata = Base.metadata


def include_object(object, name, type_, reflected, compare_to):  # noqa: A002
    """Skip pgvector internals and other extension-owned objects."""
    if type_ == "table" and name in {"alembic_version"}:
        return True
    return True


def run_migrations_offline() -> None:
    """Run migrations without a DB connection (emits SQL to stdout)."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against an actual database."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
