"""Application settings, loaded from env vars / .env file."""

from functools import lru_cache
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field, PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict

# BaseSettings(env_file=".env") below only populates fields declared on
# Settings -- anything else in .env (e.g. LANGCHAIN_*, read directly via
# os.getenv by the langsmith SDK) is silently dropped by extra="ignore" and
# never reaches os.environ. Loading .env into the real process environment
# here is what makes those third-party env-var-only integrations see it.
# A no-op in prod (no .env file there; Railway injects real env vars, which
# load_dotenv's default override=False never overwrites).
load_dotenv()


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
    # Provider for web chat only; None follows `llm_provider`. Separate so web
    # chat can move to Claude while the phone agents stay where they are.
    chat_llm_provider: Literal["openai", "anthropic"] | None = None

    # Chat agent (LangGraph ReAct concierge — dashboard widget). Multi-step
    # tool routing, longer free-form turns, persona adherence across a
    # conversation. Latency tolerance is high (~600ms invisible while the
    # user reads). Default to the higher-reasoning model per provider.
    openai_chat_model: str = "gpt-4o"
    anthropic_chat_model: str = "claude-haiku-5-5"

    # Voice assistants (Vapi-rendered, per-business). Short structured turns
    # (intake fields), real-time latency dominates UX — first-token latency
    # is felt by the caller on every turn — and persona adherence matters
    # less per-turn. Default to the lower-latency model per provider.
    openai_voice_model: str = "gpt-4o-mini"
    anthropic_voice_model: str = "claude-haiku-4-5-20251001"

    # Background classification (conversation sentiment scoring). Nobody is
    # waiting on the output mid-conversation and the response is a few
    # structured fields, so neither reasoning depth nor first-token latency
    # dominates — cost per call does. Defaults match the voice tier today, but
    # this is a separate knob on purpose: voice is tuned for latency, and a
    # future low-latency-but-premium voice model must not silently drag the
    # cost of every scored conversation up with it (tasks/lessons.md L3).
    openai_background_model: str = "gpt-4o-mini"
    anthropic_background_model: str = "claude-haiku-4-5-20251001"

    @property
    def chat_model(self) -> str:
        """Model used by the LangGraph ReAct chat agent (`app/agents/graph.py`)."""
        if (self.chat_llm_provider or self.llm_provider) == "anthropic":
            return self.anthropic_chat_model
        return self.openai_chat_model

    @property
    def voice_model(self) -> str:
        """Model used by per-business Vapi voice assistants (`agent_config_service.py`)."""
        if self.llm_provider == "anthropic":
            return self.anthropic_voice_model
        return self.openai_voice_model

    @property
    def background_model(self) -> str:
        """Model used by off-conversation classification (`app/agents/sentiment.py`)."""
        if self.llm_provider == "anthropic":
            return self.anthropic_background_model
        return self.openai_background_model

    # ── Vendor APIs ──────────────────────────────────────
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    vapi_api_key: str | None = None
    vapi_webhook_secret: str | None = None
    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_from_number: str | None = None  # E.164, e.g. +14255550100
    # E.164 Twilio number Vapi transfers callers to for a live transfer; its
    # voice webhook is /api/v1/transfer/inbound (app.services.live_transfer).
    live_transfer_bridge_number: str | None = None

    # ── Email (Resend) ────────────────────────────────────
    # Owner-alert email, e.g. the fallback when an escalation text fails
    # (app/services/email.py). From the Front Office's own Resend team, not
    # the Avansa assistant's. Email is a no-op until both are set.
    resend_api_key: str | None = None
    # Sender, e.g. "Avansa Alerts <alerts@business.avansa.ai>"; its domain must
    # be verified in Resend.
    email_from: str | None = None
    # ── Customer email: campaigns and replies (Contacts M5) ──
    # The Resend domain business emails go out from and replies come back to,
    # e.g. "mail.business.avansa.ai": verified for sending (SPF/DKIM) and
    # receiving (MX) in Resend. Kept apart from email_from's domain so
    # campaign complaints can't hurt owner-alert delivery. Unset: customer
    # email is off (sends are skipped, inbound and events webhooks answer 503).
    customer_email_domain: str | None = None
    # Signing secret (whsec_...) of the Resend webhook for emails received at
    # customer_email_domain (customers' replies).
    resend_inbound_webhook_secret: str | None = None
    # Signing secret (whsec_...) of the Resend webhook for delivery events
    # (bounced, complained) on customer email. Each Resend webhook has its own.
    resend_events_webhook_secret: str | None = None
    # Secret that signs unsubscribe links, so a link only works for the
    # address it was sent to. Any long random string; rotating it breaks
    # links in emails already sent (they'd show "this link has expired").
    email_link_secret: str | None = None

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
    # Run the in-process scheduler loop (app.services.scheduler). Leave on in
    # the one API process that serves traffic; turn off in tests, one-off
    # scripts, and any extra replica (its startup would mark the first
    # process's running jobs as lost).
    scheduler_enabled: bool = True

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

    # ── Frontend base URL ────────────────────────────────
    # Used to redirect the browser back to the dashboard after server-side
    # flows like OAuth callbacks complete. Must match the origin the user is
    # actually browsing from — set to https://business.avansa.ai in production.
    # Local dev default matches the Next.js dev server.
    frontend_base_url: str = "http://localhost:3000"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
