# Avansa

**AI front office for service businesses.** Answers calls and web chats 24/7,
qualifies leads, books appointments into the calendar you already use, and
follows up on missed calls.

Live site: <https://avansa.ai> is the company page for Avansa's two products;
this product lives at <https://business.avansa.ai> (landing page at `/`,
dashboard behind "Sign in"). Admin page (platform admins only: create
businesses, invite owners, release AI phone lines):
<https://business.avansa.ai/admin>.

---

## Repo layout

```
avansa/
├── api/                  # FastAPI backend (Python 3.14 + SQLAlchemy 2.0 + Alembic)
├── docs/                 # PRD and architecture docs
├── web/
│   ├── landing/          # Company site → Vercel as avansa.ai (company page, privacy, demos)
│   └── app/              # Front Office (Next.js 14) → business.avansa.ai (landing + dashboard)
├── vapi/                 # Vapi assistant configs (HVAC, med spa, law)
├── .env.example
├── .gitignore
├── CLAUDE.md             # Working notes for Claude / Claude Code
├── CONTRIBUTING.md       # Conventions for future contributors
└── README.md             # You are here
```

Decisions and architecture live in `docs/PRD.md` and `docs/ARCHITECTURE.md`.

---

## Quickstart

### One-time setup

Do these steps once when you first clone the repo, or after a full DB reset.

#### 1. Prerequisites

Install these tools if you don't have them:

```bash
brew install python@3.14 node postgresql@18 pgvector
npm i -g pnpm
curl -LsSf https://astral.sh/uv/install.sh | sh
```

> **One Postgres only.** If you have Postgres.app or another Postgres
> distribution installed, remove it to avoid PATH conflicts. Homebrew's
> `postgresql@18` is the one we use.

#### 2. Clone and configure env

```bash
git clone git@github.com:mrdavidlong/avansa.git
cd avansa
cp .env.example api/.env
# Edit api/.env — at minimum uncomment / fill in DATABASE_URL and ANTHROPIC_API_KEY
```

#### 3. Start Postgres

```bash
brew services start postgresql@18
# Postgres now starts automatically on login. Stop it with:
#   brew services stop postgresql@18
```

#### 4. Create the database and apply migrations

```bash
createdb avansa          # one time — creates the local database
cd api
make install             # uv sync (installs Python deps into a venv)
make migrate             # alembic upgrade head (creates all tables)
make seed                # inserts Mike's HVAC sample business
```

#### 5. Install dashboard dependencies

```bash
cd ../web/app
pnpm install
```

---

### Daily dev loop

**Postgres first.** It's installed as a `brew services` daemon, so it starts
automatically on login — after a reboot it should already be running, nothing
to do. To confirm (or start it if it isn't):

```bash
brew services list                    # postgresql@18 should show "started"
brew services start postgresql@18     # start it if it's not
```

Then open the terminal tabs:

| Tab | Command | URL |
|-----|---------|-----|
| 1 — API | `cd api && make dev` | <http://localhost:8000/docs> |
| 2 — Dashboard | `cd web/app && pnpm dev` | <http://localhost:3000> |
| 3 — Webhook tunnel *(optional)* | `ngrok http 8000` | forwards a public URL → the API |
| 4 — Landing *(optional)* | `cd web/landing && npx serve -l 8080` | <http://localhost:8080> |

The **webhook tunnel** is only needed when an external service has to reach
your local API — e.g. Vapi voice calls or Twilio inbound SMS. Copy the public
`https://…ngrok…` URL it prints into the provider's webhook config.

**To stop:** `Ctrl-C` in each tab. Postgres keeps running in the background;
stop it with `brew services stop postgresql@18` if you need to free resources.

---

### Integrations

| Integration | Setup guide |
|-------------|-------------|
| Supabase Auth (login) | [docs/SUPABASE_SETUP.md](docs/SUPABASE_SETUP.md) |
| Vapi (voice AI) | [docs/vapi-setup.md](docs/vapi-setup.md) |
| Google Calendar | [docs/google-calendar-setup.md](docs/google-calendar-setup.md) |

The Front Office landing page (`web/app/public/landing.html`) has working Vapi assistant IDs hardcoded
as fallbacks — no local env file needed. To override on Vercel, set
`NEXT_PUBLIC_VAPI_*` vars in Vercel project settings.

---

## What's where

| I want to…                         | Look at…                                          |
| ---------------------------------- | ------------------------------------------------- |
| Add a backend endpoint             | `api/app/api/v1/`                                 |
| Add a database table               | `api/app/models/__init__.py` → `make revision`    |
| Change the data model              | Same; review the diff in `alembic/versions/`      |
| Add a dashboard page               | `web/app/app/<route>/page.tsx`                    |
| Configure voice assistant (Vapi)   | Settings → Concierge Agent; see [docs/vapi-setup.md](docs/vapi-setup.md) |
| Update the company page            | `web/landing/index.html` (avansa.ai/)             |
| Update the Front Office landing page | `web/app/public/landing.html` (business.avansa.ai/) |
| Update product spec                | `docs/PRD.md`                                     |
| Update architecture                | `docs/ARCHITECTURE.md`                            |
| Understand a feature end to end    | `docs/features/` (one page per feature)           |

---

## Viewing your data (GUI)

Pick a tool — settings for local dev and prod are below.

| Tool | Notes |
|------|-------|
| **TablePlus** | Native Mac, fast, free for 2 connections. Recommended. |
| **Postico 2** | Native Mac, clean UI, free with limits. |
| **pgAdmin 4** | Official, free, cross-platform. Heavier UI. |
| **VS Code SQLTools** | Stay in your editor; install the SQLTools + Postgres driver extensions. |

### Local dev (your laptop's Postgres)

| Field | Value |
|-------|-------|
| Host | `localhost` |
| Port | `5432` |
| Database | `avansa` |
| Username | your macOS username (e.g. `davidlong`) |
| Password | *(leave blank)* |

### Prod (Supabase, via the session pooler)

**Source of truth for credentials is `api/.env.prod` `DATABASE_URL`.** Don't
guess fields — copy them out of that string. Format:

```
postgresql+asyncpg://postgres.<REF>:<PASSWORD>@aws-<N>-<REGION>.pooler.supabase.com:5432/postgres
```

Map it field-for-field:

| Field | Source in the URL |
|-------|-------------------|
| Host name/address | `aws-<N>-<REGION>.pooler.supabase.com` — **hostname only**, no `:port` or `/db` |
| Port | `5432` (session pooler — see PRODUCTION_SETUP.md §1b for why not 6543) |
| Maintenance database | `postgres` |
| Username | `postgres.<REF>` — the part between `://` and the next `:`. **The `.<REF>` suffix is required.** |
| Password | URL-decode if it contains `%` escapes (`%40` → `@`, `%23` → `#`) |
| SSL mode (Parameters tab) | `require` |

**Shortcut in pgAdmin 4:** the Register Server dialog accepts a full
`postgresql://...` URL — strip the `+asyncpg` driver suffix and paste the
rest into the **Connection string** field; pgAdmin parses it into fields
with no room for typos.

#### Two errors you'll probably hit once

- **`failed to resolve host 'aws-0-...:5432/postgres'`** — you pasted the
  whole URL tail into the Host field. The host field takes the hostname
  only; port and database are separate fields.
- **`FATAL: (ENOTFOUND) tenant/user postgres.<ref> not found`** — Supavisor
  is region-scoped and is telling you "no project with that ref exists in
  *this* region." Either the region (`us-west-2` etc.) or the project ref
  in your pgAdmin config doesn't match what's in `.env.prod`. Compare them
  character-for-character; both come from the same URL.

#### Don't have `.env.prod`?

Create it at `api/.env.prod` (gitignored). For read-only GUI access you
only need `DATABASE_URL`; grab it from the Supabase dashboard following
[docs/PRODUCTION_SETUP.md §1b](docs/PRODUCTION_SETUP.md). The scripts in
`api/scripts/` (`provision_phones.py`, `deploy_vapi_assistant.py`) also
read this file via `env $(grep -v '^#' .env.prod | xargs) ...`.

---

## Deployment

- **Landing** — Vercel project `avansa`, pushed from `web/landing/` on `main`,
  domain `avansa.ai` (`www.avansa.ai` 308-redirects to it; see
  [docs/PRODUCTION_SETUP.md](docs/PRODUCTION_SETUP.md#3d-wwwavansaai-redirect))
- **Front Office (landing page + dashboard)** — Vercel, `web/app/`, domain
  `business.avansa.ai` (live; was `app.avansa.ai` until 2026-10-27, then
  `frontoffice.avansa.ai` until 2026-10-28; neither old address serves
  anything now)
- **API** — Railway, `api/`, domain `api.avansa.ai` (live)
- **Database** — Supabase (managed Postgres with pgvector) for prod;
  local Postgres for dev
- **Voice** — Vapi, prod org `avansa-prod`; three demo numbers attached to
  the seeded prod businesses; webhook auth via org-level Bearer Token
  credential. See `docs/vapi-setup.md` → Webhook authentication.

Full runbook in [docs/PRODUCTION_SETUP.md](docs/PRODUCTION_SETUP.md).

## CI/CD

`.github/workflows/ci.yml` runs on every push and PR to `main`, two jobs in parallel:

- **`api`** — `uv sync --extra dev`, then `uv run pytest -v` against everything
  under [`api/tests/`](api/tests/) (`api/tests/*.py` plus `api/tests/agents/`,
  ~39 test files) on Python 3.12 (matches `api/Dockerfile`, not the 3.14 local
  dev venv). This includes the scripted golden tests in `api/tests/golden/`.
  No test calls a real LLM: `live_llm` tests are deselected by default and
  `tests/conftest.py` fails any unmarked test that reaches a provider. One
  carve-out, commented inline in `ci.yml`: `-k 'not
  test_next_available_day_keeps_both_options_on_that_day'` (a pre-existing
  flaky test tied to wall-clock time), which `make test` does not skip.
- **`web`** — `pnpm install --frozen-lockfile` + `pnpm typecheck` in `web/app`.
  Type-checking only — no test suite runs here today.

`.github/workflows/evals.yml` runs the live-model evals (`make eval-component`,
`make eval-e2e`) on demand, recording LangSmith experiments and
failing if any scenario's pass rate drops below its threshold. It is not a
deploy gate. Needs repo secrets `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and
`LANGCHAIN_API_KEY`. See [docs/EVALS.md](docs/EVALS.md).

Neither `ci.yml` job runs `ruff`, `mypy`, or `pnpm lint` (pre-existing lint/type debt
tracked in `docs/BACKLOG.md`).

**How a change reaches `main`:**

1. Work on a branch and open a PR against `main`. `ci.yml` runs on the PR,
   and Vercel posts preview deploys for the dashboard and landing page.
2. **Wait for every check to go green before merging.** This repo is a
   private repo on GitHub's free plan, so branch protection and rulesets aren't
   available (the API returns 403). Nothing stops a merge while CI is red or
   still running, so whoever merges is the gate.
3. Merging is a push to `main`. `ci.yml` runs again on the merge commit, and
   that run is the one Railway waits on (below). If main goes red, fix it with
   a follow-up PR rather than reverting by hand. Nothing on Railway deploys
   until main is green again.

**Vercel previews skip `docs/*` and `test/*` branches** (`git.deploymentEnabled`
in both `web/app/vercel.json` and `web/landing/vercel.json`). Those branches
can't change either site, and the free plan allows 100 deployments per rolling
24 hours, of which each PR used 4 (two previews, two on merge). So name
docs-only branches `docs/…` and test-only branches `test/…`, and batch small
docs edits into one PR. `main` always deploys.

Merging to `main` **is** deploying to prod: Vercel ships immediately and
Railway ships once CI is green.

**What actually gates a deploy:**

- **API (Railway)** — "Wait for CI" is on, so Railway holds a push's deploy
  until `ci.yml` goes green, then builds `api/Dockerfile`, runs
  `alembic upgrade head` as a pre-deploy step, and deploys. Auto-deploy on
  push to `main`.
- **Dashboard / Landing (Vercel)** — deploy on push to `main` via Vercel's own
  git integration, **not gated on `ci.yml`** — a typecheck-breaking push still
  ships. No repo-side config drives this (it's a Vercel project setting), and
  nothing currently closes this gap.
- **Vapi (voice assistants)** — not part of this pipeline at all. A prompt or
  tool-schema change only reaches live phone lines when someone manually runs
  `make deploy-vapi` (`api/scripts/deploy_vapi_assistant.py`) — no CI/cron
  trigger.

---

## Status

V0 → V1 transition (June 2026): all three prod surfaces live (landing,
dashboard, API), three demo voice assistants answering real calls into
prod DB, Supabase auth wired end-to-end. Pilot-ready; no paying customers
yet. See `docs/PRD.md` §10 for V1 scope, `tasks/lessons.md` for hard-won
deployment lessons (L7 vercel.json, L8 per-origin cookies, etc.).

---

## License

Proprietary. © 2026 Avansa.
