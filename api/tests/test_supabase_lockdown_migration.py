"""Postgres-only: the Supabase lock-down migration really closes the public API.

Supabase lets anyone holding the public ("anon") key query tables in the
`public` schema, as the `anon` or `authenticated` role. Migration
`07156adef03f` turns on row-level security and revokes those roles' access.
These tests rebuild that Supabase setup in a throwaway database (the two
roles, Supabase's default grants) and check the migration's SQL against it.

Runs when TEST_DATABASE_URL points at a Postgres server where the connecting
user can create databases and roles (any local Homebrew Postgres). Otherwise
skipped, as in CI, which has no Postgres.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import ModuleType

import asyncpg
import pytest
import pytest_asyncio

pytestmark = pytest.mark.pg

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "20261115_0020_07156adef03f_lock_down_supabase_public_api_access.py"
)

# The two roles Supabase's Data API runs requests as.
PUBLIC_ROLES = ("anon", "authenticated")


def _load_migration() -> ModuleType:
    """Import the migration file as a module so its SQL can be run directly."""
    spec = importlib.util.spec_from_file_location("lockdown_migration", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _plain_dsn(sqlalchemy_url: str) -> str:
    """Turn a SQLAlchemy asyncpg URL into the plain DSN asyncpg.connect expects."""
    return sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@pytest_asyncio.fixture
async def supabase_like_db() -> AsyncIterator[asyncpg.Connection]:
    """A scratch database set up the way a fresh Supabase project is.

    Creates the `anon` and `authenticated` roles if this server lacks them,
    grants them everything on `public` the way Supabase does by default
    (existing tables and future ones), and adds one table with a row. Yields
    a connection as the database owner; drops the database afterwards, and
    any role it had to create.
    """
    db_url = os.environ.get("TEST_DATABASE_URL")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL not set; skipping Postgres-only test")
    server_dsn = _plain_dsn(db_url)
    admin = await asyncpg.connect(server_dsn)
    scratch_name = f"lockdown_test_{uuid.uuid4().hex[:8]}"
    created_roles: list[str] = []
    try:
        for role in PUBLIC_ROLES:
            exists = await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role)
            if not exists:
                await admin.execute(f"CREATE ROLE {role} NOLOGIN")
                created_roles.append(role)
        await admin.execute(f"CREATE DATABASE {scratch_name}")
        scratch_dsn = server_dsn.rsplit("/", 1)[0] + f"/{scratch_name}"
        conn = await asyncpg.connect(scratch_dsn)
        try:
            await conn.execute(
                """
                GRANT USAGE ON SCHEMA public TO anon, authenticated;
                ALTER DEFAULT PRIVILEGES IN SCHEMA public
                    GRANT ALL ON TABLES TO anon, authenticated;
                ALTER DEFAULT PRIVILEGES IN SCHEMA public
                    GRANT ALL ON SEQUENCES TO anon, authenticated;
                CREATE TABLE public.leads (id serial PRIMARY KEY, name text);
                INSERT INTO public.leads (name) VALUES ('Pat');
                """
            )
            yield conn
        finally:
            await conn.close()
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {scratch_name}")
        for role in created_roles:
            await admin.execute(f"DROP ROLE IF EXISTS {role}")
        await admin.close()


async def _role_can_select(conn: asyncpg.Connection, role: str, table: str) -> bool:
    """Whether `role` holds the SELECT privilege on public.`table`."""
    return await conn.fetchval("SELECT has_table_privilege($1, $2, 'SELECT')", role, table)


async def test_setup_matches_supabase_before_migration(supabase_like_db):
    """Sanity check on the fixture: before the migration, both public roles
    can read the table and row-level security is off, i.e. the open state
    found in prod on 2026-11-15."""
    conn = supabase_like_db
    for role in PUBLIC_ROLES:
        assert await _role_can_select(conn, role, "public.leads")
    assert not await conn.fetchval("SELECT relrowsecurity FROM pg_class WHERE relname = 'leads'")


@pytest.mark.parametrize("role", PUBLIC_ROLES)
async def test_public_roles_cannot_read_existing_tables(supabase_like_db, role):
    """After the migration, a request as `anon` or `authenticated` is refused
    outright on a table that existed before (no privilege at all)."""
    conn = supabase_like_db
    await conn.execute(_load_migration().LOCK_DOWN_SQL)

    assert not await _role_can_select(conn, role, "public.leads")
    async with conn.transaction():
        await conn.execute(f"SET LOCAL ROLE {role}")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetch("SELECT * FROM public.leads")


async def test_row_level_security_is_on_for_every_table(supabase_like_db):
    """Every table in `public` has row-level security on, as a second lock in
    case a grant is ever added back by hand."""
    conn = supabase_like_db
    await conn.execute("CREATE TABLE public.bookings (id serial PRIMARY KEY)")
    await conn.execute(_load_migration().LOCK_DOWN_SQL)

    open_tables = await conn.fetch(
        """
        SELECT c.relname FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r' AND NOT c.relrowsecurity
        """
    )
    assert open_tables == []


@pytest.mark.parametrize("role", PUBLIC_ROLES)
async def test_tables_created_later_are_not_granted_to_public_roles(supabase_like_db, role):
    """A table a later migration creates (as the same owner) doesn't pick up
    Supabase's default grants again, because the migration revoked them."""
    conn = supabase_like_db
    await conn.execute(_load_migration().LOCK_DOWN_SQL)
    await conn.execute("CREATE TABLE public.new_feature (id serial PRIMARY KEY)")

    assert not await _role_can_select(conn, role, "public.new_feature")


async def test_owner_still_reads_rows_after_migration(supabase_like_db):
    """The backend's own connection (the table owner, like `postgres` in prod)
    still reads every row, so the app keeps working."""
    conn = supabase_like_db
    await conn.execute(_load_migration().LOCK_DOWN_SQL)

    assert await conn.fetchval("SELECT name FROM public.leads") == "Pat"


async def test_migration_can_run_twice(supabase_like_db):
    """Running the lock-down again (e.g. a re-applied migration) doesn't error
    and leaves the table locked."""
    conn = supabase_like_db
    migration = _load_migration()
    await conn.execute(migration.LOCK_DOWN_SQL)
    await conn.execute(migration.LOCK_DOWN_SQL)

    assert not await _role_can_select(conn, "anon", "public.leads")
