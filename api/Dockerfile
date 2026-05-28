# syntax=docker/dockerfile:1
#
# Production image for the Avansa API.
# Matches the local toolchain (uv + Python 3.12) so Railway builds
# behave the same as `make dev`.

FROM python:3.12-slim

# uv (pulled as a static binary — much faster than `pip install uv`).
# Pin to a minor version for reproducibility; bump deliberately.
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

WORKDIR /app

# 1) Install dependencies first, in their own layer, for Docker layer cache.
#    --frozen          → fail if uv.lock is out of date
#    --no-install-project → skip installing the `app` package itself yet
#    --no-dev          → skip dev-only deps (pytest, ruff, mypy, …)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

# 2) Copy the application code.
COPY . .

# 3) Install the project itself (now that source is present).
RUN uv sync --frozen --no-dev

# Railway injects $PORT at runtime — bind to it.
# `uv run` activates the venv created by `uv sync`.
CMD ["sh", "-c", "uv run uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
