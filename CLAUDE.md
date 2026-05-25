# CLAUDE.md

Working notes for Claude (and Claude Code) when operating in this repo.

## What this is

Avansa is an **AI front office for service businesses**. Wedge: home services
(HVAC, plumbing, electrical). Architecture is vertical-flexible — same product
extends to med spa, massage, dental, legal by changing service catalogs and
intake schemas.

David Long is a founder, ex-Porch.com / LivePerson / Amazon / Zoox.
Building toward an a16z application on May 17.

## Read these first in docs/

- `PRD.md` — product spec, V1 scope, IA, success metrics
- `ARCHITECTURE.md` — stack, data model, integration plan, agent runtime
- `README.md` — repo layout and quickstart

## Stack at a glance

| Layer       | Choice                                                     |
| ----------- | ---------------------------------------------------------- |
| Backend     | Python 3.12 + FastAPI + async SQLAlchemy 2.0 + Alembic     |
| Frontend    | Next.js 14 (App Router) + Tailwind + shadcn/ui             |
| Database    | Postgres + pgvector (Supabase in prod, local PG in dev)    |
| Voice       | Vapi (ElevenLabs voices, model follows LLM_PROVIDER)       |
| Auth        | Supabase JWT (dev fallback in `api/app/core/auth.py`)      |
| Queue       | Inngest or Trigger.dev (not yet wired)                     |
| LLM         | OpenAI gpt-4o (default) or Anthropic Claude — set `LLM_PROVIDER=openai\|anthropic` in `.env` |

## Working principles for this project

1. **Don't rebuild GoHighLevel.** When in doubt, refer to the "explicitly NOT
   building" lists in PRD §9 and ARCHITECTURE §13. We are a focused front
   office — not a generic agent builder, not a CRM replacement, not a website
   builder.
2. **One source of truth per concern.** Schema lives in `app/models/`; pricing
   lives in PRD; service catalog lives in seed/db. Don't duplicate.
3. **Trust and fallback are P0.** Per PRD §11: owner-approval mode default ON
   for the first 14 days of any pilot. Conservative booking rules. Full audit
   trail. Don't ship features that break this.
   - Booking is per-business and **off by default for new businesses**
     (`businesses.settings_json.booking_enabled`). In off mode the agent
     captures a `preferred_time` onto the lead and uses
     `update_lead_change_request` for reschedule/cancel — it never offers
     specific slots or creates calendar events. Owners turn booking on from
     Settings → Availability. Single source of truth is
     `app.models.business_booking_enabled()`; for legacy rows missing the
     key it defaults to True so pre-toggle pilots keep working. The seed
     business (Mike's HVAC) explicitly overrides to `True` so local dev
     keeps exercising the full booking flow.
4. **Tenant isolation is non-negotiable.** Every business-scoped table has a
   `business_id` FK with an index. Every API query filters by
   `user.business_id`. Don't write code that lets one business see another's
   data.
5. **The receptionist is the wedge, not the product.** Long-term we're an
   agent platform. Don't take shortcuts that paint us into a single-vertical
   corner (e.g. hard-coded HVAC fields outside service_catalog).

## Where to find things

- API endpoints → `api/app/api/v1/`
- ORM models → `api/app/models/__init__.py`  (single file by design)
- Pydantic schemas → `api/app/schemas/__init__.py`
- Migrations → `api/alembic/versions/`
- Seed data → `api/scripts/seed.py`
- Dashboard pages → `web/app/app/<route>/page.tsx`
- Voice assistant configs → `vapi/*.json`
- Landing page → `web/landing/index.html`

## Common commands

```bash
# Backend
cd api
make dev              # uvicorn --reload
make test
make migrate          # alembic upgrade head
make revision m="msg" # new autogen migration
make seed             # insert Mike's HVAC

# Dashboard
cd web/app
pnpm dev              # next dev
pnpm typecheck

# Landing (static)
cd web/landing
python -m http.server 8080
```

## Conventions Claude should follow

- **Python**: ruff for lint+format (config in `pyproject.toml`). Use async
  everywhere — no sync DB calls. Type hints required on every function.
  Pydantic v2 (`from_attributes=True`, not `orm_mode`).
- **TypeScript**: strict mode on. Server Components by default; mark client
  components with `"use client"`. Use the `api` object in `lib/api.ts` for
  all backend calls.
- **SQL**: never write raw migrations; use `make revision` and review the
  autogen output before applying.
- **Secrets**: never commit `.env`. Use `.env.example` as the template. All
  new env vars must be documented there.
- **Tests**: at minimum a smoke test per new model and per new endpoint.

## Dev auth fallback (important)

When `ENV=dev` (default) and there's no `Authorization` header, the API
returns a hardcoded user matching the seed business:

- `user.id = 11111111-1111-1111-1111-111111111111`
- `user.email = avansa.biz1@gmail.com`
- `user.business_id = 22222222-2222-2222-2222-222222222222`
- `user.role = owner`

This means `curl http://localhost:8000/api/v1/leads` works without any
authentication setup. To exercise the real Supabase JWT path, set `ENV=prod`
and provide a real Bearer token.

## What NOT to do in this repo

- ❌ Don't write code that depends on a specific vertical (e.g. "if
  vertical=hvac"). Verticals are config, not branches.
- ❌ Don't add features that aren't in PRD V1 scope without explicit sign-off.
- ❌ Don't introduce a new database. We use Postgres + pgvector. Don't reach
  for Redis, Mongo, or Pinecone.
- ❌ Don't generate "agent builder" UI. Agents are configured via Settings,
  not designed via drag-drop.
- ❌ Don't store raw call audio long-term. Transcripts only, deleted after
  7 days per ARCHITECTURE §11.

## When in doubt

Re-read PRD §11 (trust/fallback) and PRD §18 (non-goals). They've been the
two most useful documents for keeping scope honest.
