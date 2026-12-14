.PHONY: help install dev run test migrate migrate-prod revision seed lint typecheck clean eval-component eval-e2e eval-costs

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2}'

install:  ## Install all deps (incl. dev) into a uv-managed venv
	uv sync --extra dev

dev: install  ## Run the API in autoreload mode
	uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

run:  ## Run the API in production mode
	uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2

test:  ## Run the test suite
	uv run pytest -v

migrate:  ## Apply latest Alembic migration (dev DB from .env)
	uv run alembic upgrade head

migrate-prod:  ## Apply latest Alembic migration to PROD (reads DATABASE_URL from .env.prod)
	@test -f .env.prod || { \
		echo "❌ api/.env.prod not found. Create it (gitignored — the secret never gets committed) with one line:"; \
		echo "   DATABASE_URL='postgresql+asyncpg://postgres.<ref>:<pw>@aws-<N>-us-west-2.pooler.supabase.com:5432/postgres'"; \
		echo "   Use the Supabase Session pooler string (host …pooler.supabase.com, port 5432, user postgres.<ref>)."; \
		exit 1; \
	}
	@echo "⚠️  Migrating the PRODUCTION database (DATABASE_URL from api/.env.prod)…"
	@set -a; . ./.env.prod; set +a; uv run alembic upgrade head

revision:  ## Create a new Alembic migration (use: make revision m="add foo column")
	uv run alembic revision --autogenerate -m "$(m)"

downgrade:  ## Roll back one migration
	uv run alembic downgrade -1

seed:  ## Seed the dev DB with sample data
	uv run python scripts/seed.py

deploy-vapi:  ## Push rendered system prompt + tools to Vapi for all businesses with an assistant ID
	uv run python scripts/deploy_vapi_assistant.py

deploy-vapi-bootstrap:  ## Same as deploy-vapi but also creates assistants for businesses that don't have one yet (use on a fresh Vapi workspace)
	uv run python scripts/deploy_vapi_assistant.py --include-uncreated

check-vapi-drift:  ## Diff every live Vapi assistant against render_vapi_assistant(); non-zero exit on any drift
	uv run python scripts/check_vapi_drift.py

create-demo-assistants:  ## Create the 3 landing-page demo assistants in the current Vapi workspace
	uv run python scripts/create_demo_assistants.py

reset-db:  ## DROP & recreate dev DB (DANGEROUS — local only)
	@echo "Dropping and recreating dev database..."
	uv run alembic downgrade base
	uv run alembic upgrade head
	uv run python scripts/seed.py

eval-component:  ## Live component evals (T2b) as a LangSmith experiment; billable (EVAL_ARGS="--scenario <id> --budget-usd 1")
	uv run python -m evals.run_langsmith component $(EVAL_ARGS)

eval-e2e:  ## Live end-to-end evals (T3: simulator + judge) as a LangSmith experiment; billable
	uv run python -m evals.run_langsmith e2e $(EVAL_ARGS)

eval-costs:  ## What paid AI tests cost in the last 30 days, by day and branch (free)
	uv run python -m evals.cost_log

lint:  ## Lint with ruff
	uv run ruff check .
	uv run ruff format --check .

format:  ## Auto-format with ruff
	uv run ruff format .
	uv run ruff check --fix .

typecheck:  ## Static type-check with mypy
	uv run mypy app

clean:  ## Remove caches
	find . -type d -name __pycache__ -exec rm -rf {} +
	find . -type d -name .pytest_cache -exec rm -rf {} +
	find . -type d -name .ruff_cache -exec rm -rf {} +
	find . -type d -name .mypy_cache -exec rm -rf {} +
