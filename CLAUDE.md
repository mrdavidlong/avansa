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
- `ROADMAP.md` — strategy and proposed future features (not V1 scope
  until signed off)
- `features/` — one page per feature: use cases, user flows, how it works.
  Write or update the feature's page in the same PR as any feature change
  (template in `features/README.md`)

## Stack at a glance

| Layer       | Choice                                                     |
| ----------- | ---------------------------------------------------------- |
| Backend     | Python 3.14 (floor 3.12) + FastAPI + async SQLAlchemy 2.0 + Alembic |
| Frontend    | Next.js 14 (App Router) + Tailwind + shadcn/ui             |
| Database    | Postgres + pgvector (Supabase in prod, local PG in dev)    |
| Voice       | Vapi (ElevenLabs voices, model follows LLM_PROVIDER)       |
| Auth        | Supabase JWT (dev fallback in `api/app/core/auth.py`)      |
| Jobs        | In-process scheduler + `scheduled_tasks` table (`app/services/scheduler.py`) |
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
   - How the AI handles scheduling is a single per-business **booking mode**
     (`businesses.settings_json.booking_mode`), one of:
     `none` | `preferred_time` | `booking_link` | `calendar`. New businesses
     default to **`none`** (pure message-taker — never asks a time or books).
     Owners pick a richer mode from Settings → **Appointment Booking**. Single
     source of truth is `app.models.business_booking_mode()` (a plain reader,
     defaulting to `none`); `business_booking_enabled()` (== `calendar`) and
     `business_booking_link_url()` (the URL only in `booking_link` mode) are
     derived accessors. The four modes:
     - **`none`** — collect name/phone/service, `create_lead`, "the team will
       follow up." No `preferred_time`, no slots, no link.
     - **`preferred_time`** — also captures a `preferred_time` window onto the
       lead; uses `update_lead_change_request` for reschedule/cancel. Never
       offers specific slots or creates calendar events.
     - **`booking_link`** — the agent's *primary* action when the customer wants to
       book is `send_booking_link`, which surfaces the owner's own scheduling URL
       (`settings_json.booking_link_url`; Calendly, their site, etc.). The tool
       is **channel-aware** (keyed off `current_source`): on a **phone call** it
       texts the link, in a fixed order: name (asked on its own, never in the
       same turn as the caller-ID check), number, `create_lead`, spoken SMS
       consent, then send. Placeholder names like "unknown" are stored as no
       name (`lead_tools.clean_customer_name`). In
       **web chat** there's nothing to text, so it returns the link for the agent
       to paste straight into the conversation (no phone number, no SMS — tool
       log `status="shared_in_chat"`). Texts go through `app.services.sms.send_sms`
       (shared Twilio number; no-ops without creds). Opt-outs (STOP) arrive at
       `POST /api/v1/sms/inbound` and write an `SmsOptOut` row keyed on the
       (customer number, Avansa number) pair — the same pair carriers enforce
       on. `send_sms` checks that ledger on every send, so the rule holds for
       any caller; a blocked send comes back as `status="opted_out"`.
       `send_sms` also enforces per-business **SMS test mode**
       (`settings_json.sms_test_mode`, off unless explicitly true; owners
       turn it on while testing): every
       caller must pass `customer_of=business` for a customer text or
       `customer_of=None` for a team text, and in test mode a customer text
       only goes to numbers on the Team & alerts list (else
       `status="suppressed_test_mode"`). See docs/features/customer-texts.md.
       Requires A2P 10DLC registration — see docs/SMS_AND_FOLLOWUPS_SETUP.md.
     - **`calendar`** — the agent offers real slots and books them via the
       native scheduler, optionally synced to Google Calendar (the GCal
       `Integration` row, managed in Settings → Appointment Booking (under the
       "Book on a calendar" option), is the source of truth for native-vs-Google;
       the adapter factory auto-selects). When Google is connected, an owner can
       also flip `settings_json.video_meeting_enabled` ("Enable video meeting")
       to attach a Google Meet link to each booking (stored on
       `bookings.meeting_url`); read it via `business_video_meeting_enabled()`.
       Errored GCal syncs can be retried via `POST /bookings/{id}/resync`
       ("Retry sync" on the booking detail page) once Google is reconnected.
       Setup, video meetings, retry sync, and publishing the OAuth app to stop
       the 7-day token expiry are documented in `docs/google-calendar-setup.md`.
     The mode gates the chat toolset (`get_tools(mode)`), the Vapi schema, and
     the `concierge.j2` branches. `run_vapi_tool_call()` also refuses booking
     tools server-side as defense in depth against a stale Vapi config. The
     seed business (Mike's HVAC) sets `booking_mode: "calendar"` so local dev
     keeps exercising the full booking flow. Legacy `booking_enabled` /
     `sms_booking_link_enabled` keys were backfilled into `booking_mode` by an
     Alembic data migration and removed.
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
- Company page (avansa.ai/) → `web/landing/index.html`; Front Office
  landing page (business.avansa.ai/) → `web/app/public/landing.html`,
  served at `/` of the dashboard app by a rewrite in `web/app/next.config.js`.
  Don't edit
  `privacy.html`, `terms.html`, `widget.js` or the demo pages without
  checking `tasks/home-page.md` "Must not change" (Google/Twilio have them on file).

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
npx serve -l 8080   # NOT python -m http.server — that ignores vercel.json's
                    # cleanUrls, so /demo 404s locally but works in prod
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
