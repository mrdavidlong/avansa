"""Test fixtures.

For unit tests we run against an ephemeral SQLite-async database — fast and
hermetic. Tests that need pgvector or PG-specific behavior should be marked
``@pytest.mark.pg`` and run against a real Postgres in CI.

Note: SQLite doesn't support JSONB, gen_random_uuid(), or pgvector. Importing
evals.isolated_db gives those columns SQLite variants before any model is built:
  - JSONB → JSON (transparent to the ORM)
  - Vector → Text (embedding tests are skipped in this suite; the column exists
    but stores nothing useful — that's intentional)
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

# app.core.config calls load_dotenv(), which would turn on LangSmith tracing
# from a developer's api/.env — every test run would then upload traces to the
# shared LangSmith project (spending its monthly trace quota and burying real
# runs in test noise). load_dotenv never overrides a variable that is already
# set, so pinning these to false here, before any app import, keeps the suite
# hermetic. Both spellings: the SDK accepts either.
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGSMITH_TRACING"] = "false"
# A test that starts the app's lifespan must not start the scheduler loop: it
# would settle "running" tasks in whatever database api/.env points at.
os.environ["SCHEDULER_ENABLED"] = "false"

from collections.abc import AsyncIterator, Iterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Importing evals.isolated_db gives Base.metadata's Postgres-only columns
# SQLite variants (PG UUID/JSONB/Vector → SQLite types), before any model is
# built — shared with the eval
# harness so tests and evals build the schema identically.
from app.api.v1 import chat as chat_module
from app.core.database import get_db
from app.main import app
from app.models import Agent, Base, Business, Message
from evals.isolated_db import SQLITE_MEMORY_URL


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine(SQLITE_MEMORY_URL, future=True)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest_asyncio.fixture
async def db(engine) -> AsyncIterator[AsyncSession]:
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as session:
        yield session


@pytest.fixture
def business_id() -> uuid.UUID:
    return uuid.UUID("22222222-2222-2222-2222-222222222222")


# The request/response methods every LangChain chat model routes through. A
# real provider call — sync or async, streamed or not — goes via one of these.
_CHAT_MODEL_NETWORK_METHODS: tuple[str, ...] = ("_generate", "_agenerate", "_stream", "_astream")

LIVE_LLM_GUARD_MESSAGE = (
    "real LLM call in a unit test — mark it `live_llm` or stub it "
    "(e.g. monkeypatch run_chat_turn, graph._build_llm, or create_react_agent)"
)


class RealLLMCallInUnitTestError(RuntimeError):
    """Raised when a test without the ``live_llm`` marker reaches a real chat model."""


@pytest.fixture(autouse=True)
def _block_real_llm_calls(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly if a unit test would make a real (billable) LLM request.

    Guards the whole class of bug where an endpoint test silently runs the real
    agent (test_api_chat.py did, for months). The block sits on the provider
    chat-model classes' network methods rather than on ``graph._build_llm``,
    because ``sentiment.py`` / ``summarize.py`` import ``_build_llm`` by name
    and ``test_llm_provider.py`` legitimately constructs real model objects —
    constructing is free, only the request costs money.

    Tests that stub ``_build_llm`` / ``create_react_agent`` / ``run_chat_turn``
    never reach these methods, so they are unaffected. Tests marked
    ``@pytest.mark.live_llm`` (excluded from default runs by ``addopts``) are
    allowed through.
    """
    if request.node.get_closest_marker("live_llm") is not None:
        return

    from langchain_anthropic import ChatAnthropic
    from langchain_openai import ChatOpenAI

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise RealLLMCallInUnitTestError(LIVE_LLM_GUARD_MESSAGE)

    for model_cls in (ChatOpenAI, ChatAnthropic):
        for method_name in _CHAT_MODEL_NETWORK_METHODS:
            monkeypatch.setattr(model_cls, method_name, _refuse)


@pytest.fixture(autouse=True)
def _keep_fake_costs_out_of_the_shared_log(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Fake models report made-up usage; only real paid tests belong in the cost log."""
    if request.node.get_closest_marker("live_llm") is None:
        monkeypatch.setenv("AVANSA_EVAL_COST_LOG", str(tmp_path / "eval-costs.jsonl"))


@pytest.fixture(autouse=True)
def _no_live_google_calendar_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Availability reads a connected Google Calendar's events; never for real in tests.

    Tests that connect a fake Google integration would otherwise make a real
    (slow, failing) Google API call on every availability lookup. The stub
    returns an empty calendar; tests of the busy-time logic replace it with
    their own events.
    """
    monkeypatch.setattr(
        "app.adapters.booking.google_calendar._list_calendar_events",
        lambda integration, start_utc, end_utc: [],
    )


@pytest.fixture(autouse=True)
def _no_live_sentiment_calls(monkeypatch) -> None:
    """Make sentiment scoring a no-op unless a test explicitly stubs it.

    ``GET /conversations/{id}`` scores sentiment lazily, so without this any
    endpoint test that opens a conversation would make a real LLM call — slow,
    non-deterministic, and billable. Returning None is the module's own
    "nothing to record" path, so callers behave exactly as they do when the
    transcript is empty.

    Tests that exercise the scoring logic override this with their own stub;
    monkeypatch in the test body wins over an autouse fixture.
    """
    from app.agents import sentiment as sentiment_mod

    async def _no_call(_db, _conversation_id):
        return None

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _no_call)


@pytest.fixture
def owner_phone_on_alert_list() -> Iterator[None]:
    """Treat a new test Business's settings_json.notification_phone as its owner on the alert list.

    Alerts go to the alert_recipients table (AlertRecipient) since
    2026-11-08; the migration that introduced it moved each business's old
    notification_phone into the list as a consented "Owner". Older tests set
    up a business the old way. With this fixture, flushing such a Business
    adds that same recipient, so those tests keep exercising the real
    notify path. Opt in per module with
    ``pytestmark = pytest.mark.usefixtures("owner_phone_on_alert_list")``.
    """
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.models import AlertRecipient, Business
    from app.services.sms import normalize_e164

    def _add_owner_recipient(session: Session, _flush_context: object, _instances: object) -> None:
        for obj in list(session.new):
            if not isinstance(obj, Business):
                continue
            phone = normalize_e164(str((obj.settings_json or {}).get("notification_phone") or ""))
            if phone:
                if obj.id is None:
                    obj.id = uuid.uuid4()  # normally assigned at insert; needed now for the FK
                session.add(
                    AlertRecipient(
                        business_id=obj.id,
                        position=0,
                        name="Owner",
                        phone=phone,
                        sms_enabled=True,
                        email_enabled=False,
                        sms_consent="granted",
                    )
                )

    event.listen(Session, "before_flush", _add_owner_recipient)
    try:
        yield
    finally:
        event.remove(Session, "before_flush", _add_owner_recipient)


# --- The public chat endpoint (test_api_chat.py, test_chat_limits.py) ---

BUSINESS_ID = "22222222-2222-2222-2222-222222222222"
STUB_REPLY = "Stubbed agent reply."


@dataclass
class RecordedTurn:
    """One call the stubbed agent received from the chat endpoint."""

    user_message: str
    conversation_id: str
    # Bodies of the prior Message rows passed in as history, oldest first.
    prior_bodies: list[str] = field(default_factory=list)


@pytest.fixture
def stub_agent(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> list[RecordedTurn]:
    """Replace run_chat_turn in the endpoint module with a canned reply.

    Returns the list of turns the stub received so tests can assert what the
    endpoint handed the agent. Skipped for ``live_llm`` tests, which need the
    real agent.
    """
    recorded: list[RecordedTurn] = []
    if request.node.get_closest_marker("live_llm") is not None:
        return recorded

    async def _fake_run_chat_turn(
        *,
        business_id: str,
        conversation_id: str,
        user_message: str,
        prior_messages: list[Message],
        db: AsyncSession,
    ) -> str:
        recorded.append(
            RecordedTurn(
                user_message=user_message,
                conversation_id=conversation_id,
                prior_bodies=[m.body for m in prior_messages],
            )
        )
        return STUB_REPLY

    monkeypatch.setattr(chat_module, "run_chat_turn", _fake_run_chat_turn)
    return recorded


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    """Mike's HVAC with its chat agent, as BUSINESS_ID."""
    biz = Business(
        id=uuid.UUID(BUSINESS_ID),
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    db.add(
        Agent(
            business_id=uuid.UUID(BUSINESS_ID),
            type="concierge",
            opening_message=(
                "Hello, welcome to Mike's HVAC. What can we do for you today? "
                "Just let us know"
            ),
            tone="friendly_concise",
            use_knowledge=True,
            voice_agent_enabled=False,
        )
    )
    await db.flush()
    return biz


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    """The API, using this test's database."""
    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)
