"""The test suite's SQLite column types don't depend on test order.

Regression for BACKLOG "SQLite type swap is order-dependent": the Postgres →
SQLite type swap used to happen at the first CREATE TABLE, but queries keep
the column types from when the mappers were first configured. A test that
built a model object before any database existed made every later lookup by
UUID silently return nothing.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]

# Runs in a fresh interpreter so the mappers are guaranteed unconfigured when
# the script starts, whatever ran earlier in this pytest process.
_MODEL_BEFORE_DATABASE_SCRIPT = textwrap.dedent(
    """
    import asyncio, uuid
    from sqlalchemy import select
    from evals.isolated_db import isolated_session
    from app.models import Business

    business_id = uuid.uuid4()
    # Building any model configures the mappers, before a database exists.
    Business(id=uuid.uuid4(), name="early", timezone="UTC", vertical="hvac", plan="pilot")

    async def main():
        async with isolated_session() as session:
            session.add(Business(
                id=business_id, name="Acme", timezone="UTC", vertical="hvac", plan="pilot",
            ))
            await session.commit()
            found = await session.execute(select(Business.name).where(Business.id == business_id))
            print(found.scalar())

    asyncio.run(main())
    """
)


def test_uuid_lookup_works_when_a_model_is_built_before_any_database() -> None:
    """A Business built before any test database exists, then a fresh
    database: looking a business up by its UUID still finds it ("Acme"),
    instead of silently matching nothing."""
    result = subprocess.run(
        [sys.executable, "-c", _MODEL_BEFORE_DATABASE_SCRIPT],
        cwd=API_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Acme"


def test_postgres_columns_keep_their_postgres_types() -> None:
    """The SQLite stand-ins are dialect variants: compiled for Postgres, a
    UUID column is still UUID and a JSONB column still JSONB, so pg-marked
    tests in the same run talk to Postgres with native types."""
    from sqlalchemy.dialects import postgresql, sqlite

    import evals.isolated_db  # noqa: F401  (registers the variants)
    from app.models import Business

    id_type = Business.__table__.c.id.type
    settings_type = Business.__table__.c.settings_json.type
    assert id_type.compile(dialect=postgresql.dialect()) == "UUID"
    assert settings_type.compile(dialect=postgresql.dialect()) == "JSONB"
    assert id_type.compile(dialect=sqlite.dialect()) == "VARCHAR(36)"
    assert settings_type.compile(dialect=sqlite.dialect()) == "JSON"
