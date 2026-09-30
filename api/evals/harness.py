"""Run one scenario end to end against the real agent runtime on a throwaway DB.

The harness plays the part of ``app/api/v1/chat.py``: it persists each customer
message, calls the real ``run_chat_turn`` (real prompt, real LangGraph agent,
real tools, real DB writes), and persists the reply — so history replay is
exactly what production sees. Who writes the customer's messages is pluggable
(:class:`CustomerDriver`): fixed turns for component evals, an LLM persona for
end-to-end evals (evals/simulator.py). Which model answers is pluggable too:
the configured production model by default, or a scripted fake for the
deterministic golden tests (tests/golden/).

Isolation and safety, per run:
- a brand-new in-memory database (evals.isolated_db) — never dev/prod Postgres;
- every outbound SMS path intercepted and recorded, Twilio creds blanked, so an
  eval can never text a real phone (owner alerts included);
- knowledge search uses its no-embedding path (SQLite has no pgvector), which
  returns the whole — small — eval knowledge base.
The only network calls left are to the LLM providers (and LangSmith, when an
experiment is being recorded).
"""

from __future__ import annotations

import importlib
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol
from unittest.mock import patch

from langchain_core.language_models import BaseChatModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import graph as graph_module
from app.agents.tools import messaging as messaging_module
from app.core.config import settings
from app.models import Conversation, Message, ToolLog
from app.services import owner_notifications as owner_notifications_module
from app.services import sms as sms_module
from app.services.sms import SmsResult
from evals.checks import CheckResult, run_checks
from evals.cost import UsageTotals, track_usage
from evals.fixtures import SeededWorld, seed_world
from evals.isolated_db import isolated_session
from evals.schema import Scenario

# importlib, not `from app.agents.tools import search_knowledge`: the package
# re-exports the *tool* under that name, which shadows the module.
search_knowledge_module = importlib.import_module("app.agents.tools.search_knowledge")

# Status the intercepted sender reports back to the tool. Not "sent", so the
# agent is never told a text went out (send_booking_link treats it as a failure).
INTERCEPTED_SMS_STATUS = "intercepted_by_eval"


@dataclass(frozen=True)
class Turn:
    """One customer message and the agent's reply to it."""

    customer: str
    agent: str
    latency_ms: float  # wall-clock time of run_chat_turn for this message


@dataclass(frozen=True)
class ToolCallRecord:
    """One tool_logs row written during the run (the tool's own audit record)."""

    tool: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    error: str | None


@dataclass
class RunResult:
    """Everything one scenario run produced — the input to checks, judge and reports."""

    scenario_id: str
    turns: list[Turn] = field(default_factory=list)
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    checks: list[CheckResult] = field(default_factory=list)
    # (to, body) of every SMS the agent attempted; should always be empty in chat.
    sms_attempts: list[tuple[str, str]] = field(default_factory=list)
    # The system prompt the agent saw on its last turn (business config + state);
    # the judge grades groundedness against it.
    system_prompt: str | None = None
    # Set when the run crashed (e.g. the model API failed); a crashed run fails.
    error: str | None = None
    # Tokens used by every model call in the run (agent and simulated customer).
    usage: UsageTotals = field(default_factory=UsageTotals)

    @property
    def checks_passed(self) -> bool:
        """True when the run finished and every outcome check held."""
        return self.error is None and all(c.passed for c in self.checks)

    @property
    def tools_called(self) -> list[str]:
        """Tool names in call order."""
        return [t.tool for t in self.tool_calls]

    def transcript_text(self, include_greeting: str | None = None) -> str:
        """The conversation as plain text, e.g. for the judge or a report."""
        lines = [f"AGENT: {include_greeting}"] if include_greeting else []
        for turn in self.turns:
            lines.append(f"CUSTOMER: {turn.customer}")
            lines.append(f"AGENT: {turn.agent}")
        return "\n".join(lines)


class CustomerDriver(Protocol):
    """Produces the customer's next message, or None when the conversation is over."""

    async def next_message(self, scenario: Scenario, turns: list[Turn]) -> str | None:
        """Return the next customer message given the turns so far, or None to stop."""
        ...


class FixedTurnsDriver:
    """Replays ``scenario.fixed_turns`` verbatim, then stops (component evals)."""

    async def next_message(self, scenario: Scenario, turns: list[Turn]) -> str | None:
        """Return the next scripted turn, or None once all have been sent."""
        index = len(turns)
        return scenario.fixed_turns[index] if index < len(scenario.fixed_turns) else None


class OutboundRecorder:
    """Stands in for ``send_sms`` everywhere; records attempts, never sends."""

    def __init__(self) -> None:
        # (to, body) per attempted send, in order.
        self.attempts: list[tuple[str, str]] = []

    async def send_sms(self, _db: AsyncSession, to: str, body: str) -> SmsResult:
        """Record the attempt and report it as not delivered."""
        self.attempts.append((to, body))
        return SmsResult(ok=False, status=INTERCEPTED_SMS_STATUS, error="SMS blocked in evals")


@contextmanager
def neutralize_outbound() -> Iterator[OutboundRecorder]:
    """Block every outbound side effect for the duration of an eval run.

    Patches ``send_sms`` at its definition and at each module that imported it
    by name (tools/messaging.py, services/owner_notifications.py), and blanks
    the Twilio credentials as a second, independent layer — even an unpatched
    caller would hit ``send_sms``'s no-creds no-op. Knowledge-search embedding
    is disabled too (see module docstring).
    """
    recorder = OutboundRecorder()

    async def _no_embedding(_query: str) -> None:
        return None

    with (
        patch.object(sms_module, "send_sms", recorder.send_sms),
        patch.object(messaging_module, "send_sms", recorder.send_sms),
        patch.object(owner_notifications_module, "send_sms", recorder.send_sms),
        patch.object(settings, "twilio_account_sid", None),
        patch.object(settings, "twilio_auth_token", None),
        patch.object(settings, "twilio_from_number", None),
        patch.object(search_knowledge_module, "_embed", _no_embedding),
    ):
        yield recorder


@contextmanager
def _model_override(llm_factory: Callable[[], BaseChatModel] | None) -> Iterator[None]:
    """Swap the agent's chat model for ``llm_factory()`` (scripted tests), or no-op."""
    if llm_factory is None:
        yield
        return
    with patch.object(graph_module, "_build_llm", lambda model=None: llm_factory()):
        yield


class ChatSession:
    """One web-chat conversation on the isolated DB, persisted like chat.py does."""

    def __init__(self, db: AsyncSession, world: SeededWorld) -> None:
        self.db = db
        self.world = world
        # Oldest first; grows by (customer, ai) per turn.
        self.history: list[Message] = list(world.history)

    async def send(self, text: str) -> Turn:
        """Persist ``text`` as the customer, run the real agent turn, persist the reply."""
        prior = list(self.history)
        inbound = Message(
            conversation_id=self.world.conversation_id,
            direction="in",
            sender_type="customer",
            body=text,
        )
        self.db.add(inbound)
        await self.db.flush()

        started = time.perf_counter()
        reply = await graph_module.run_chat_turn(
            business_id=str(self.world.business_id),
            conversation_id=str(self.world.conversation_id),
            user_message=text,
            prior_messages=prior,
            db=self.db,
        )
        latency_ms = (time.perf_counter() - started) * 1000

        outbound = Message(
            conversation_id=self.world.conversation_id,
            direction="out",
            sender_type="ai",
            body=reply,
        )
        self.db.add(outbound)
        await self.db.flush()
        self.history.extend([inbound, outbound])
        return Turn(customer=text, agent=reply, latency_ms=latency_ms)


async def _tool_calls(db: AsyncSession) -> list[ToolCallRecord]:
    """All tool_logs rows in this run's DB (it holds exactly one business)."""
    rows = (await db.execute(select(ToolLog))).scalars().all()
    return [
        ToolCallRecord(tool=r.tool_name, input=r.input_json, output=r.output_json, error=r.error)
        for r in rows
    ]


async def run_scenario(
    scenario: Scenario,
    driver: CustomerDriver,
    *,
    llm_factory: Callable[[], BaseChatModel] | None = None,
) -> RunResult:
    """Run ``scenario`` once on a fresh isolated DB and evaluate its outcome checks.

    Args:
        scenario: The golden-set case.
        driver: Supplies customer messages (fixed turns or a simulator).
        llm_factory: Optional replacement for the agent's chat model — used by
            the deterministic golden tests. None means the production model.

    Returns:
        The run's turns, tool calls, SMS attempts, final system prompt and
        check results. A crash is captured in ``error`` (and fails the run)
        rather than raised, so one bad run doesn't abort a whole experiment.
    """
    result = RunResult(scenario_id=scenario.id)
    with (
        neutralize_outbound() as outbound,
        _model_override(llm_factory),
        track_usage() as usage,
    ):
        async with isolated_session() as db:
            world = await seed_world(db, scenario)
            session = ChatSession(db, world)
            try:
                for _ in range(scenario.max_turns):
                    message = await driver.next_message(scenario, result.turns)
                    if message is None:
                        break
                    result.turns.append(await session.send(message))
            except Exception as exc:  # recorded, and the run is marked failed
                result.error = f"{type(exc).__name__}: {exc}"
            conversation = await db.get(Conversation, world.conversation_id)
            result.system_prompt = conversation.system_prompt if conversation else None
            result.tool_calls = await _tool_calls(db)
            result.sms_attempts = list(outbound.attempts)
            result.checks = await run_checks(
                db, scenario, world, [t.agent for t in result.turns], result.sms_attempts
            )
    result.usage = usage
    return result
