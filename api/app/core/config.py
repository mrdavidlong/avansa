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

    # ── Auth (stub; wire Supabase JWT later) ─────────────
    supabase_url: str | None = None
    supabase_anon_key: str | None = None
    supabase_jwt_secret: str | None = None  # used to verify tokens server-side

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
