"""Application settings, loaded from env vars / .env file."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Avansa API settings.

    Read from environment variables (or a local .env file in dev).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── App ──────────────────────────────────────────────
    env: Literal["dev", "staging", "prod"] = "dev"
    debug: bool = True
    app_name: str = "Avansa API"
    api_v1_prefix: str = "/api/v1"

    # ── Logging ──────────────────────────────────────────
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_to_file: bool = False
    log_retention_days: int = 30

    # CORS — comma-separated list of allowed origins
    cors_origins: str = "http://localhost:3000,http://localhost:3001,https://avansa.ai"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    # ── Database ─────────────────────────────────────────
    # Format: postgresql+asyncpg://user:pass@host:port/dbname
    database_url: PostgresDsn = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/avansa",
    )

    @property
    def sync_database_url(self) -> str:
        """Alembic needs the sync driver (psycopg2 or psycopg).

        We translate asyncpg → psycopg for migrations.
        """
        return str(self.database_url).replace("+asyncpg", "")

    # ── Auth ─────────────────────────────────────────────
    # Supabase JWTs are verified via JWKS (ES256). The signing keys are
    # fetched from <supabase_url>/auth/v1/.well-known/jwks.json, so no
    # shared secret is required server-side. The publishable key
    # (SUPABASE_ANON_KEY) is a frontend concern only — set it in
    # web/app/.env.local as NEXT_PUBLIC_SUPABASE_ANON_KEY.
    supabase_url: str | None = None

    # ── LLM ──────────────────────────────────────────────
    llm_provider: Literal["openai", "anthropic"] = "openai"
    openai_model: str = "gpt-4o"
    anthropic_model: str = "claude-sonnet-4-6"

    # ── Vendor APIs ──────────────────────────────────────
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    vapi_api_key: str | None = None
    vapi_webhook_secret: str | None = None
    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_from_number: str | None = None  # E.164, e.g. +14255550100

    # ── Supabase admin (server-only) ─────────────────────
    # Server-side secret API key (sb_secret_...) from Supabase project
    # Settings → API → API Keys. NEVER expose to the browser. Used only
    # by api/app/services/supabase_admin.py to invite users and create
    # accounts on behalf of an admin/owner. Legacy service_role JWTs
    # still work too — the admin REST endpoints accept either format.
    supabase_service_role_key: str | None = None

    # ── Background workers ───────────────────────────────
    # Disable the in-process follow-up dispatcher in tests / one-off scripts.
    followup_dispatcher_enabled: bool = True
    followup_dispatcher_interval_seconds: int = 60

    # ── Webhooks ─────────────────────────────────────────
    # Public base URL of this API server, no trailing slash.
    # Shared by Vapi (tool-call server URL) and Google Calendar push notifications.
    # Local dev: set to your ngrok tunnel, e.g. https://abc.ngrok-free.app
    # Production: set to the deployed API origin, e.g. https://api.avansa.ai
    webhook_url: str | None = None

    # ── Google Calendar OAuth ─────────────────────────────
    google_client_id: str | None = None
    google_client_secret: str | None = None
    google_redirect_uri: str = "http://localhost:8000/api/v1/integrations/google/callback"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
