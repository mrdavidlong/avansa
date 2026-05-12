"""Avansa FastAPI application.

Run locally with::

    make dev          # uvicorn with --reload
    make run          # uvicorn without reload (prod-ish)

Healthcheck at GET /healthz. Versioned API mounted at /api/v1.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import api_v1
from app.core.config import get_settings
from app.schemas import Health

settings = get_settings()

# ── Logging setup ───────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(message)s",
    level=logging.DEBUG if settings.debug else logging.INFO,
)
structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer()
        if settings.env != "dev"
        else structlog.dev.ConsoleRenderer(),
    ],
)
log = structlog.get_logger()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    log.info("avansa.startup", env=settings.env, debug=settings.debug)
    yield
    log.info("avansa.shutdown")


app = FastAPI(
    title="Avansa API",
    version="0.1.0",
    description="AI front office for service businesses.",
    lifespan=lifespan,
    # In dev expose /docs and /redoc; flip behind auth in prod.
    docs_url="/docs" if settings.env != "prod" else None,
    redoc_url="/redoc" if settings.env != "prod" else None,
)

# ── CORS ────────────────────────────────────────────────────────────────────
# Dashboard (Next.js) calls this API from another origin in dev and from
# app.avansa.ai in prod. Configured via env (comma-separated).
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/healthz", response_model=Health, tags=["meta"])
async def healthcheck() -> Health:
    """Liveness probe. Does NOT touch the database — that's /readyz territory."""
    return Health(status="ok", env=settings.env, version="0.1.0")


@app.get("/", include_in_schema=False)
async def root() -> dict[str, str]:
    return {"service": "avansa-api", "docs": "/docs"}


app.include_router(api_v1, prefix="/api/v1")
