.PHONY: help install dev run test migrate revision seed lint typecheck clean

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

migrate:  ## Apply latest Alembic migration
	uv run alembic upgrade head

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

create-demo-assistants:  ## Create the 3 landing-page demo assistants in the current Vapi workspace
	uv run python scripts/create_demo_assistants.py

reset-db:  ## DROP & recreate dev DB (DANGEROUS — local only)
	@echo "Dropping and recreating dev database..."
	uv run alembic downgrade base
	uv run alembic upgrade head
	uv run python scripts/seed.py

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
