# Avansa

**AI front office for service businesses.** Answers calls and web chats 24/7,
qualifies leads, books appointments into the calendar you already use, and
follows up on missed calls.

Live landing page: <https://avansa.ai>

---

## Repo layout

This is a monorepo with four top-level concerns:

```
avansa/
├── api/                  # FastAPI backend (Python 3.12 + SQLAlchemy 2.0 + Alembic)
├── docs/                  # PRD and architecture docs
├── web/
│   ├── landing/          # Marketing site → deployed to Vercel as avansa.ai
│   └── app/              # Dashboard (Next.js 14) → deployed as app.avansa.ai
├── vapi/                 # Vapi assistant configs (HVAC, med spa, law)
├── .env.example
├── .gitignore
├── CLAUDE.md             # Working notes for Claude / Claude Code
├── CONTRIBUTING.md       # Conventions for future-self
└── README.md             # You are here
```

Decisions and architecture live in `PRD_v3.md` and `ARCHITECTURE_v3.md` in docs/ (in Claude project context, not the repo).

---

## Quickstart (full local dev)

### 1. Prerequisites

- Python 3.12+ (`brew install python@3.12`)
- Node 20+ (`brew install node`)
- pnpm 9 (`npm i -g pnpm`)
- uv (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
- Postgres 16+ with pgvector (`brew install postgresql@16 pgvector`)

### 2. Clone and set up env

```bash
git clone git@github.com:mrdavidlong/avansa.git
cd avansa
cp .env.example .env
# Edit .env — at minimum set DATABASE_URL, ANTHROPIC_API_KEY, VAPI_API_KEY
```

### 3. Backend

```bash
cd api
make install      # uv sync
createdb avansa
make migrate      # alembic upgrade head
make seed         # creates Mike's HVAC sample business
make dev          # → http://localhost:8000/docs
```

### 4. Dashboard

```bash
cd web/app
pnpm install
pnpm dev          # → http://localhost:3000
```

### 5. Landing page

Static — open `web/landing/index.html` directly or:

```bash
cd web/landing
python -m http.server 8080
# → http://localhost:8080
```

### 6. Vapi assistants

Import the configs in `vapi/` to your Vapi dashboard. See `vapi/README.md`.
Set the assistant IDs in `web/landing/.env.local` so the demo buttons work.

---

## What's where

| I want to…                         | Look at…                                          |
| ---------------------------------- | ------------------------------------------------- |
| Add a backend endpoint             | `api/app/api/v1/`                                 |
| Add a database table               | `api/app/models/__init__.py` → `make revision`    |
| Change the data model              | Same; review the diff in `alembic/versions/`      |
| Add a dashboard page               | `web/app/app/<route>/page.tsx`                    |
| Tweak voice assistant behavior     | `vapi/<assistant>.json` → re-upload to Vapi       |
| Update the marketing site          | `web/landing/index.html`                          |
| Update product spec                | `PRD_v3.md`                                       |
| Update architecture                | `ARCHITECTURE_v3.md`                              |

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
skeletons in place, no real customers yet. See `PRD_v3.md` §10 for V1 scope.

---

## License

Proprietary. © 2026 Avansa.
