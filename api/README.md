# Avansa API

FastAPI backend for Avansa. Async SQLAlchemy 2.0, Pydantic v2, Alembic, Supabase
Auth (JWT). Python 3.12+.

## Quickstart

```bash
# 1. Install deps (uv handles venv + lockfile)
make install

# 2. Set up env
cp ../.env.example .env
# Edit .env: at minimum set DATABASE_URL.
# Local Postgres example:
#   DATABASE_URL=postgresql+asyncpg://avansa:avansa@localhost:5432/avansa

# 3. Create DB and apply migrations
createdb avansa     # or use your tool of choice
make migrate

# 4. Seed sample data (Mike's HVAC)
make seed

# 5. Run dev server
make dev
# → http://localhost:8000
# → http://localhost:8000/docs
# → http://localhost:8000/healthz
```

## Project layout

```
api/
├── app/
│   ├── main.py              # FastAPI app + CORS + /healthz
│   ├── core/
│   │   ├── config.py        # Pydantic Settings (env-driven)
│   │   ├── database.py      # async engine + get_db dep
│   │   └── auth.py          # Supabase JWT verify + dev fallback
│   ├── models/              # SQLAlchemy 2.0 ORM (single-file)
│   ├── schemas/             # Pydantic v2 request/response
│   └── api/v1/              # Versioned API routers
│       ├── business.py
│       ├── conversations.py
│       ├── leads.py
│       ├── bookings.py
│       └── followups.py
├── alembic/                 # Migrations (autogenerate-friendly)
├── scripts/seed.py          # Sample data seeder
├── tests/                   # pytest-asyncio
├── pyproject.toml           # uv-managed deps
└── Makefile                 # Common commands
```

## Common commands

| Command            | What it does                              |
| ------------------ | ----------------------------------------- |
| `make install`     | Resolve and install all deps via uv       |
| `make dev`         | Run uvicorn with `--reload`               |
| `make run`         | Run uvicorn (no reload)                   |
| `make test`        | `pytest -v`                               |
| `make migrate`     | `alembic upgrade head`                    |
| `make revision m="msg"` | New autogen migration                |
| `make downgrade`   | `alembic downgrade -1`                    |
| `make seed`        | Insert Mike's HVAC sample data            |
| `make reset-db`    | Drop, re-migrate, re-seed (destructive)   |
| `make lint`        | `ruff check .`                            |
| `make format`      | `ruff format .`                           |
| `make typecheck`   | `mypy app`                                |

## Auth model

`app/core/auth.py` verifies a Supabase JWT from the `Authorization: Bearer <jwt>`
header. In dev (when `ENV=dev`) and no header is present, it returns a hardcoded
user matching the seed business (`mike@mikeshvac.example.com`,
`business_id=22222222-...`) so you can poke endpoints from curl without
spinning up Supabase first.

When real auth lands:
1. Set `SUPABASE_URL` and `SUPABASE_JWT_SECRET` in `.env`
2. Add `business_id` and `role` as custom claims to Supabase user metadata
3. Set `ENV=prod` to disable the dev fallback

## Migrations

Schema lives in `app/models/__init__.py`. After any change:

```bash
make revision m="add agent feedback table"
# Review the generated file in alembic/versions/
make migrate
```

The initial migration (`20260511_0001_initial.py`) creates all 14 tables plus
the `pgcrypto` and `vector` extensions and an IVFFlat index on
`knowledge_chunks.embedding` for cosine similarity search.

## Testing notes

Tests run against in-memory SQLite via `aiosqlite` (see `tests/conftest.py`),
which is fast but means JSONB columns are transparently swapped to JSON and the
pgvector `embedding` column is dropped. For tests that need real Postgres
features, mark them `@pytest.mark.pg` and run against a real DB in CI.

## TODOs visible in the code

Bookings endpoints have `TODO: call GoogleCalendarAdapter` comments — that's
the next backend work after the dashboard wiring is up. The adapter pattern is
described in ARCHITECTURE_v3 §5.
