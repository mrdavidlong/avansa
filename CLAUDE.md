# Avansa — Claude Code project instructions

## Project overview
Avansa is an AI front office for service businesses. Wedge: home services.
Stack: Python 3.12 + FastAPI + Postgres + pgvector, Next.js + Tailwind, Vapi, Twilio, Anthropic Claude.

## Conventions
- Python: use uv for package management. Format with ruff. Type hints required.
- TypeScript: pnpm. Strict mode. Prefer functional components.
- Tests: pytest for backend, vitest for frontend. Run after every milestone.
- DB: SQLAlchemy 2.0 async, Alembic migrations.
- Secrets: env vars only, never commit. Use `.env.example` for templates.

## Workflow
- After every meaningful change: run tests, then commit with conventional commit message.
- If a test fails, do NOT push or proceed. Fix it.
- Write tests for every new business-logic function. Skip tests only for one-liners and pure UI.
- Use `uv run pytest -xvs` for backend tests.

## Architecture decisions
- One shared knowledge base per business; no per-document permissions.
- Booking adapter pattern: write Google Calendar implementation directly first; extract interface when second adapter exists.
- Trust mode: owner-approval default ON for first 14 days per business.

## Things to NEVER do
- Add CRM features (campaigns, custom fields, pipelines beyond lead stages)
- Add website builder, payment processing, SEO features
- Use RAG for structured data (hours, availability, durations)
- Auto-book if confidence is low or intake is incomplete
- Store raw call audio beyond 7 days