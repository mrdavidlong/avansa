# Avansa API

FastAPI backend for Avansa. Async SQLAlchemy 2.0, Pydantic v2, Alembic, Supabase
Auth (JWT). Python 3.12+ — local venvs are built on 3.14.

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

# 4. Seed sample data (Mike's HVAC + Glow Med Spa + admin user)
make seed

# 5. Smoke-test the API (server must be running — open a second terminal)
make dev &

# Regular owner — sees own business
curl -s http://localhost:8000/api/v1/me | jq .

# Platform admin — sees platform_admin:true
curl -s -H "X-Avansa-Dev-Admin: 1" http://localhost:8000/api/v1/me | jq .

# Admin list all businesses (paginated)
curl -s -H "X-Avansa-Dev-Admin: 1" http://localhost:8000/api/v1/admin/businesses | jq .

# Admin acting as Glow Med Spa
curl -s -H "X-Avansa-Dev-Admin: 1" \
     -H "X-Avansa-Acting-Business-Id: 22222222-2222-2222-2222-222222222223" \
     http://localhost:8000/api/v1/leads | jq .

# 6. Run dev server
# → http://localhost:8000
# → http://localhost:8000/docs
# → http://localhost:8000/healthz
```

## Environment files

Each service owns its own env file:

| Path                    | Read by             | Notes                                   |
| ----------------------- | ------------------- | --------------------------------------- |
| `/.env.example`         | nobody (template)   | committed; source of truth for var names |
| `api/.env`              | pydantic-settings   | backend secrets — **not** committed     |
| `web/app/.env.local`    | Next.js             | frontend `NEXT_PUBLIC_*` vars — optional, only needed when overriding defaults |

Do **not** put env files at the repo root. Backend secrets (`ANTHROPIC_API_KEY`,
`DATABASE_URL`, `VAPI_API_KEY`) must not sit next to frontend env, where
something prefixed `NEXT_PUBLIC_` would get bundled into the browser.

`pydantic-settings` reads `.env` relative to the process CWD. `make dev`
runs from `api/`, so the file must be at `api/.env`. Shell-exported env vars
always take precedence over the file.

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
│   ├── adapters/
│   │   └── booking/         # BookingAdapter ABC + Native impl (factory.py selects per business)
│   └── api/v1/              # Versioned API routers
│       ├── me.py            # GET /me — caller profile + impersonation context
│       ├── admin.py         # GET /admin/businesses — platform-admin only
│       ├── business.py
│       ├── conversations.py
│       ├── leads.py
│       ├── bookings.py
│       ├── availability.py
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
| `make test`        | `pytest -v` — unit + scripted golden tests; never calls a real LLM |
| `make eval-component` | Live component evals → LangSmith experiment (billable; see docs/EVALS.md) |
| `make eval-e2e`    | Live end-to-end evals (simulated customer + judge) → LangSmith experiment (billable) |
| `make eval-costs`  | What paid AI tests cost, by day and branch (free) |
| `make migrate`     | `alembic upgrade head`                    |
| `make revision m="msg"` | New autogen migration                |
| `make downgrade`   | `alembic downgrade -1`                    |
| `make seed`        | Seed Mike's HVAC, Glow Med Spa, admin user (idempotent) |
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

Add `X-Avansa-Dev-Admin: 1` in dev to return `david@avansa.ai` (`platform_admin=True`)
instead. This unlocks `/admin/*` routes and the `X-Avansa-Acting-Business-Id`
impersonation header. Every business switch is written to `tool_logs` for audit.

### Resolving business membership from the JWT

When a real Supabase JWT comes in, the decoder accepts two shapes:

1. **Fast path** — the JWT contains explicit custom claims `business_id` and
   `role` (set via a Supabase Auth Hook; see `docs/PRODUCTION_SETUP.md` Step 5).
   Used directly. No DB hit.
2. **Fallback** — claims are absent (Supabase default). The decoder looks up
   the `users` row by `auth_provider_id == sub`, then by `email` (back-filling
   `auth_provider_id` on first hit). One DB round-trip per request.
   If no `users` row matches → **401** (never silently grant access).

This means new prod deployments work immediately without configuring an Auth
Hook — the hook is a perf optimization, not a prerequisite.

### Production setup

1. Set `SUPABASE_URL` and `SUPABASE_JWT_SECRET` in `.env`
2. Set `ENV=prod` to disable the dev fallback
3. Create a Supabase user for each row in `users`, and either:
   - Pre-populate `users.auth_provider_id` (set `DEMO_OWNER_AUTH_PROVIDER_ID`
     / `ADMIN_AUTH_PROVIDER_ID` env vars before `make seed`), or
   - Let the first sign-in back-fill it via the fallback path.

See `docs/PRODUCTION_SETUP.md` for the full prod runbook.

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

`20260512_0002_provider_excl.py` adds a Postgres `EXCLUDE` constraint
preventing same-provider overlap on `bookings` (excluding cancelled rows),
backed by the `btree_gist` extension.

`20260512_0003_platform_admin.py` adds `platform_admin BOOLEAN NOT NULL DEFAULT FALSE`
to `users`, enabling the Avansa staff role and business impersonation via
`X-Avansa-Acting-Business-Id`.

Note: `alembic_version.version_num` is VARCHAR(32) by default, so new
revision IDs must fit in 32 chars unless that column is widened first.

## Testing notes

Tests run against in-memory SQLite via `aiosqlite` (see `tests/conftest.py`),
which is fast but means JSONB columns are transparently swapped to JSON and
the `knowledge_chunks` table (with its pgvector `embedding` column) is
skipped at `create_all` time. For tests that need real Postgres features —
pgvector, `EXCLUDE` constraints, JSONB operators — mark them
`@pytest.mark.pg`; they skip automatically unless `TEST_DATABASE_URL` is set
to an asyncpg URL with migrations applied.

## Logging

structlog wires through stdlib logging. Two sinks:

- **stdout** — always on. `ConsoleRenderer` (colored) when `ENV=dev`, JSON
  otherwise. Production deploys (Fly / Railway) aggregate stdout — leave it
  alone there.
- **`api/logs/avansa.log`** — optional, JSON, rotated nightly. Toggled by
  `LOG_TO_FILE`. The file is git-ignored.

Rotation is a stdlib `TimedRotatingFileHandler` (`when="midnight"`,
`backupCount=LOG_RETENTION_DAYS`). The active file is always `avansa.log`;
yesterday's becomes `avansa.log.2026-05-11`, etc. Files older than
`LOG_RETENTION_DAYS` are deleted automatically.

### Env vars

| Var                  | Default | When to change                                          |
| -------------------- | ------- | ------------------------------------------------------- |
| `LOG_TO_FILE`        | `false` | Set `true` in local dev `.env` for a tailable file. Keep `false` in prod — Fly/Railway aggregate stdout, and writing files from multi-worker processes races on rotation. |
| `LOG_LEVEL`          | `INFO`  | `DEBUG` while diagnosing a specific issue locally. `WARNING` if a noisy environment overwhelms aggregation cost. Never set to `ERROR`/`CRITICAL` — you lose request traces. |
| `LOG_RETENTION_DAYS` | `30`    | Lower (7–14) if disk is tight in dev; ignored in prod since `LOG_TO_FILE=false`. |

### Where logs live

- **Local dev**: `api/logs/avansa.log` (CWD-relative — the Makefile runs
  uvicorn from `api/`). Tail with `tail -f api/logs/avansa.log | jq .`.
- **Prod (Fly)**: `fly logs -a <app>` — streams from stdout.
- **Prod (Railway)**: project dashboard → Logs tab.

### What each level means in practice

The level filter is applied at the root logger, so anything below the
threshold is dropped before formatting.

| Level      | When emitted (this codebase)                                                |
| ---------- | --------------------------------------------------------------------------- |
| `DEBUG`    | Per-request SQL (when `sqlalchemy.engine` is unlocked from its `WARNING` floor), per-step LangGraph node entry/exit, parsed webhook payloads. Verbose — useful in a single dev tab, painful in prod. |
| `INFO`     | App lifecycle (`avansa.startup`, `avansa.shutdown`), inbound API requests (uvicorn access log), lead/booking creation, Vapi call lifecycle events, agent decisions worth auditing. **Default.** |
| `WARNING`  | Recoverable oddities: a fallback was used (owner-approval skipped a borderline booking), a vendor API retried and succeeded, deprecated route hit, suspicious-but-not-rejected webhook signature. |
| `ERROR`    | A request failed but the process is fine: 5xx returned to client, DB query exception, Vapi webhook signature mismatch, Anthropic/Twilio call failed after retries. |
| `CRITICAL` | The service can't keep doing its job: DB pool exhausted, migrations on the wrong revision at boot, secret manifestly missing in prod. Rare. |

The structured audit of agent **tool calls and decisions** lives in the
`tool_logs` Postgres table — that's a separate concern from these
operational logs. LangSmith covers LangGraph traces.

### Multi-worker caveat

`make run` uses `--workers 2`. Don't combine that with `LOG_TO_FILE=true` —
the two workers race on the midnight rename. Startup will warn if `ENV=prod`
and `LOG_TO_FILE=true` are both set.

## Booking adapters

Booking ops route through a per-business adapter selected by
`businesses.settings_json.booking_adapter`. V1 ships:

| Adapter | Status | Notes |
| ------- | ------ | ----- |
| `native` (default) | Live | Availability + bookings backed by `provider_availability` and `bookings`. Per-business gap between consecutive same-provider bookings (`settings_json.appointment_gap_min`, default 0). |
| `google_calendar` | Stub | Selector raises `NotImplementedError`; integration is the next backend work. |
| `housecallpro`, `boulevard`, `mindbody` | V1.5 / V2 | Not started. |

The ABC and dataclass payload types live in `app/adapters/booking/base.py`;
selection in `factory.py`. See `docs/ARCHITECTURE.md` §4–§5 for the design intent.
