"""Avansa FastAPI application.

Run locally with::

    make dev          # uvicorn with --reload
    make run          # uvicorn without reload (prod-ish)

Healthcheck at GET /healthz. Versioned API mounted at /api/v1.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import logging.config
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import api_v1
from app.core.config import get_settings
from app.schemas import Health
from app.services import scheduler
from app.services.calendar_jobs import ensure_watch_renewal_scheduled
from app.services.calendar_jobs import register_jobs as register_calendar_jobs
from app.services.caller_type_jobs import register_jobs as register_caller_type_jobs
from app.services.campaigns import register_jobs as register_campaign_jobs
from app.services.email import email_creds_loaded
from app.services.escalation_jobs import register_jobs
from app.services.sms import sms_creds_loaded

settings = get_settings()

# ── Logging setup ───────────────────────────────────────────────────────────
# structlog → stdlib logging → handlers (stdout always; rotating file if enabled).
# Shared pre-chain runs on every event (structlog + foreign stdlib records);
# each handler's ProcessorFormatter picks the final renderer.
_shared_processors: list[structlog.types.Processor] = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso"),
    structlog.processors.StackInfoRenderer(),
    structlog.processors.format_exc_info,
]

_console_renderer: structlog.types.Processor = (
    structlog.dev.ConsoleRenderer(colors=True)
    if settings.env == "dev"
    else structlog.processors.JSONRenderer()
)

_handlers: dict[str, dict] = {
    "stdout": {"class": "logging.StreamHandler", "formatter": "console"},
}
if settings.log_to_file:
    Path("logs").mkdir(parents=True, exist_ok=True)
    _handlers["file"] = {
        "class": "logging.handlers.TimedRotatingFileHandler",
        "filename": "logs/avansa.log",
        "when": "midnight",
        "backupCount": settings.log_retention_days,
        "encoding": "utf-8",
        "formatter": "json",
    }

logging.config.dictConfig(
    {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "console": {
                "()": structlog.stdlib.ProcessorFormatter,
                "processor": _console_renderer,
                "foreign_pre_chain": _shared_processors,
            },
            "json": {
                "()": structlog.stdlib.ProcessorFormatter,
                "processor": structlog.processors.JSONRenderer(),
                "foreign_pre_chain": _shared_processors,
            },
        },
        "handlers": _handlers,
        "root": {"level": settings.log_level, "handlers": list(_handlers.keys())},
        "loggers": {
            "uvicorn": {"level": settings.log_level, "handlers": [], "propagate": True},
            "uvicorn.error": {"level": settings.log_level, "handlers": [], "propagate": True},
            "uvicorn.access": {"level": settings.log_level, "handlers": [], "propagate": True},
            "sqlalchemy.engine": {"level": "WARNING", "handlers": [], "propagate": True},
        },
    }
)

structlog.configure(
    processors=[*_shared_processors, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=True,
)
log = structlog.get_logger()

if settings.log_to_file and settings.env == "prod":
    log.warning("logging.file_enabled_in_prod", note="prefer stdout aggregation")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Log whether outbound SMS is actually wired (never logs the secrets). Makes a
    # prod skipped_no_creds easy to triage: creds_loaded=false at boot means the
    # process can't see the Twilio env vars (deploy/scoping), not a carrier issue.
    log.info(
        "avansa.startup",
        env=settings.env,
        debug=settings.debug,
        sms_creds_loaded=sms_creds_loaded(),
        email_creds_loaded=email_creds_loaded(),
        scheduler_enabled=settings.scheduler_enabled,
    )
    # Runs the jobs set for later (re-alerts, reminders, purges), including
    # any that came due while the API was down. Handlers register first, so a
    # job that came due during the deploy finds its handler.
    register_jobs()
    register_calendar_jobs()
    register_caller_type_jobs()
    register_campaign_jobs()
    if settings.scheduler_enabled:
        # Starts (or restarts) the recurring Google Calendar watch check.
        await ensure_watch_renewal_scheduled()
    scheduled = asyncio.create_task(scheduler.run_forever()) if settings.scheduler_enabled else None
    yield
    if scheduled is not None:
        scheduled.cancel()
        # Cancelling is the normal way the loop ends at shutdown.
        with contextlib.suppress(asyncio.CancelledError):
            await scheduled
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
# business.avansa.ai in prod. Configured via env (comma-separated). Pass the
# parsed list: given the raw string, Starlette matches origins by substring.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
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
