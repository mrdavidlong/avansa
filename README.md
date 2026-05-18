# Avansa

**AI front office for service businesses.** Answers calls and web chats 24/7,
qualifies leads, books appointments into the calendar you already use, and
follows up on missed calls.

Live landing page: <https://avansa.ai>

---

## Repo layout

```
avansa/
├── api/                  # FastAPI backend (Python 3.12 + SQLAlchemy 2.0 + Alembic)
├── docs/                 # PRD and architecture docs
├── web/
│   ├── landing/          # Marketing site → deployed to Vercel as avansa.ai
│   └── app/              # Dashboard (Next.js 14) → deployed as app.avansa.ai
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
brew install python@3.12 node postgresql@18 pgvector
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

Open three terminal tabs:

| Tab | Command | URL |
|-----|---------|-----|
| 1 — API | `cd api && make dev` | <http://localhost:8000/docs> |
| 2 — Dashboard | `cd web/app && pnpm dev` | <http://localhost:3000> |
| 3 — Landing *(optional)* | `cd web/landing && python -m http.server 8080` | <http://localhost:8080> |

**To stop:** `Ctrl-C` in each tab. Postgres keeps running in the background;
stop it with `brew services stop postgresql@18` if you need to free resources.

---

### Integrations

| Integration | Setup guide |
|-------------|-------------|
| Supabase Auth (login) | [docs/SUPABASE_SETUP.md](docs/SUPABASE_SETUP.md) |
| Vapi (voice AI) | [docs/vapi-setup.md](docs/vapi-setup.md) |
| Google Calendar | [docs/google-calendar-setup.md](docs/google-calendar-setup.md) |

The landing page (`web/landing/index.html`) has working Vapi assistant IDs hardcoded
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
| Update the marketing site          | `web/landing/index.html`                          |
| Update product spec                | `docs/PRD.md`                                     |
| Update architecture                | `docs/ARCHITECTURE.md`                            |

---

## Viewing your data (GUI)

Connect to the local Postgres database with any of these tools:

| Tool | Notes |
|------|-------|
| **TablePlus** | Native Mac, fast, free for 2 connections. Recommended. |
| **Postico 2** | Native Mac, clean UI, free with limits. |
| **pgAdmin 4** | Official, free, cross-platform. Heavier UI. |
| **VS Code SQLTools** | Stay in your editor; install the SQLTools + Postgres driver extensions. |

Connection settings for all tools:

| Field | Value |
|-------|-------|
| Host | `localhost` |
| Port | `5432` |
| Database | `avansa` |
| Username | your macOS username (e.g. `davidlong`) |
| Password | *(leave blank)* |

---

## Deployment

- **Landing** — Vercel, pushed from `web/landing/` on `main`, domain `avansa.ai`
- **Dashboard** — Vercel, `web/app/`, domain `app.avansa.ai` (TBD)
- **API** — Fly.io or Railway, `api/`, domain `api.avansa.ai` (TBD)
- **Database** — Supabase (managed Postgres with pgvector) for prod;
  local Postgres for dev

---

## Status

V0 (May 2026): landing live, Vapi demos working, backend + dashboard
skeletons in place, no real customers yet. See `docs/PRD.md` §10 for V1 scope.

---

## License

Proprietary. © 2026 Avansa.
