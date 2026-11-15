"""lock down supabase public api access

Supabase serves every table in the `public` schema over its Data API
(PostgREST), and the dashboard ships Supabase's public ("anon") key to every
browser so people can sign in. Until this migration, every Avansa table had
row-level security off and the `anon` and `authenticated` roles could SELECT
from all of them (Supabase grants that by default), so anyone holding the
public key could read every business's customers, leads and transcripts.

Nothing in Avansa reads tables through the Data API: the backend connects to
Postgres directly as `postgres` (which bypasses row-level security), and the
dashboard uses Supabase only for sign-in. So the public roles need no table
access at all. This migration closes it two ways, so either one alone keeps
the data private:

1. Turns on row-level security for every table in `public`, with no policies.
   A role without BYPASSRLS then sees zero rows.
2. Revokes all table and sequence privileges from `anon` and `authenticated`,
   and changes the default privileges so tables created by later migrations
   (run as `postgres`) don't get those grants again.

Local dev and CI databases have no `anon` role, so step 2 is skipped there.
Tables added later also need row-level security. Tests:
`tests/test_supabase_lockdown_migration.py`. To verify prod: `docs/OPERATIONS.md` §6.

Revision ID: 07156adef03f
Revises: d86f03793d48
Create Date: 2026-11-15 00:20:22.889765

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "07156adef03f"
down_revision: Union[str, None] = "d86f03793d48"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Supabase's two roles that requests to the public Data API run as: `anon`
# for visitors with only the public key, `authenticated` for signed-in users.
SUPABASE_PUBLIC_ROLES = "anon, authenticated"

# Runs as one statement: loops over every ordinary table in `public` and turns
# on row-level security, then strips the public roles' privileges if they
# exist (they only do on Supabase). Idempotent, so re-running is harmless.
LOCK_DOWN_SQL = f"""
DO $$
DECLARE
    public_table record;
BEGIN
    FOR public_table IN
        SELECT tablename FROM pg_tables WHERE schemaname = 'public'
    LOOP
        EXECUTE format(
            'ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY',
            public_table.tablename
        );
    END LOOP;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon')
       AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {SUPABASE_PUBLIC_ROLES};
        REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {SUPABASE_PUBLIC_ROLES};
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            REVOKE ALL ON TABLES FROM {SUPABASE_PUBLIC_ROLES};
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            REVOKE ALL ON SEQUENCES FROM {SUPABASE_PUBLIC_ROLES};
    END IF;
END
$$;
"""

# Downgrade turns row-level security back off but deliberately does NOT
# re-grant the public roles: reopening every table to anyone with the public
# key is never a state we want to roll back into, and the app doesn't need
# those grants to work.
UNLOCK_RLS_SQL = """
DO $$
DECLARE
    public_table record;
BEGIN
    FOR public_table IN
        SELECT tablename FROM pg_tables WHERE schemaname = 'public'
    LOOP
        EXECUTE format(
            'ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY',
            public_table.tablename
        );
    END LOOP;
END
$$;
"""


def upgrade() -> None:
    """Turn on row-level security everywhere and revoke public-role access."""
    op.execute(LOCK_DOWN_SQL)


def downgrade() -> None:
    """Turn row-level security off again; public-role grants stay revoked."""
    op.execute(UNLOCK_RLS_SQL)
