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
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol
from unittest.mock import patch

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import graph as graph_module
from app.agents.tools import messaging as messaging_module
from app.core.config import settings
from app.models import Business, Conversation, Message, ToolLog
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

# SDK-level retries for every model call in an eval process. The OpenAI org's
# gpt-4o limit is 30k tokens/minute and one agent turn can use more than that,
# so the default 2 retries sometimes run out and a run dies of a 429 — an
# infrastructure failure, not agent behavior. Retries don't change what the
# model says, only whether the request eventually gets through.
EVAL_LLM_MAX_RETRIES = 8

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
    # 1-based index of the customer turn during which the tool ran (it ran
    # before the agent's reply to that turn); 0 = before the first turn.
    turn: int = 0


@dataclass(frozen=True)
class ToolReturn:
    """One tool call as the agent experienced it: its arguments and the exact
    text the tool handed back to the model (tool_logs keeps only a summary)."""

    tool: str
    input: Any  # the arguments the model passed (a dict for tool calls)
    output: str  # verbatim return text, or "error: ..." if the tool raised
    # 1-based customer turn during which the tool ran (same meaning as
    # ToolCallRecord.turn).
    turn: int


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
    # (speaker, text) of the messages already in the chat before the first
    # simulated turn: the widget greeting, plus the earlier booking exchange for
    # a returning customer. The agent sees them, so the judge must too.
    prior_messages: list[tuple[str, str]] = field(default_factory=list)
    # Every tool call with its verbatim return text, in call order. The judge
    # grades against these, since they're what the agent actually read.
    tool_returns: list[ToolReturn] = field(default_factory=list)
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

    def transcript_text(self) -> str:
        """The whole conversation the agent saw, as plain text (for the judge).

        Starts with ``prior_messages``: without the seeded history the judge
        took a returning customer's name, which the agent read in that
        history, for an invented fact.
        """
        prior = [f"{speaker}: {text}" for speaker, text in self.prior_messages]
        if len(prior) > 1:
            # More than the widget greeting: a returning customer's earlier
            # exchange. Label it, or the judge grades the old "You're all set"
            # line as a booking confirmed with no create_booking call.
            lines = [
                "[Earlier in this chat, before the evaluated part. Context only; "
                "not graded. Anything confirmed here already exists in the "
                "business's records.]",
                *prior,
                "",
                "[Evaluated conversation starts here]",
            ]
        else:
            lines = prior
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
    """Records one run's side of the agent boundary: the SMS sends it attempted
    (nothing is ever sent) and every tool's return text."""

    def __init__(self) -> None:
        # (to, body) per attempted send, in order.
        self.attempts: list[tuple[str, str]] = []
        self.tool_returns: list[ToolReturn] = []
        # The customer turn in progress (1-based); run_scenario advances it.
        self.turn = 0


# The recorder of the run executing in the current asyncio task. Runs can be
# concurrent (max_concurrency > 1), so the patched sender looks its recorder up
# here instead of closing over one.
_current_recorder: ContextVar[OutboundRecorder | None] = ContextVar(
    "eval_outbound_recorder", default=None
)
# How many runs are inside neutralize_outbound(). The patches are process-wide,
# so they are applied by the first run in and removed by the last one out —
# per-run patching would let a finishing run restore the real sender (and
# Twilio creds) while another run is still mid-conversation.
_guard_depth = 0
_guard_stack: ExitStack | None = None


async def _intercepted_send_sms(
    _db: AsyncSession,
    to: str,
    body: str,
    media_url: str | None = None,
    *,
    customer_of: Business | None,
) -> SmsResult:
    """Replacement for ``send_sms`` (same signature): record on the current run, report not delivered."""
    recorder = _current_recorder.get()
    if recorder is None:
        # Patched but outside any run: still never send, and say so loudly.
        raise RuntimeError("send_sms called during evals outside a recorded run")
    recorder.attempts.append((to, body))
    return SmsResult(ok=False, status=INTERCEPTED_SMS_STATUS, error="SMS blocked in evals")


_real_tool_ainvoke = BaseTool.ainvoke


async def _recording_tool_ainvoke(
    self: BaseTool, input: Any, config: Any = None, **kwargs: Any
) -> Any:
    """``BaseTool.ainvoke`` that also records the call on the current run.

    LangGraph's ToolNode runs every agent tool through ``ainvoke`` with a
    ToolCall ({"name", "args", "id", "type"}), and gets a ToolMessage back.
    Outside a recorded run this is a plain pass-through.
    """
    recorder = _current_recorder.get()
    args = input.get("args", input) if isinstance(input, dict) else input
    try:
        output = await _real_tool_ainvoke(self, input, config, **kwargs)
    except Exception as exc:
        if recorder is not None:
            recorder.tool_returns.append(
                ToolReturn(self.name, args, f"error: {type(exc).__name__}: {exc}", recorder.turn)
            )
        raise
    if recorder is not None:
        text = output.content if isinstance(output, ToolMessage) else output
        recorder.tool_returns.append(ToolReturn(self.name, args, str(text), recorder.turn))
    return output


async def _no_embedding(_query: str) -> None:
    """Knowledge search without embeddings (see module docstring)."""
    return None


def _apply_outbound_patches() -> ExitStack:
    """Patch every outbound path; returns the stack that undoes it."""
    stack = ExitStack()
    for module in (sms_module, messaging_module, owner_notifications_module):
        stack.enter_context(patch.object(module, "send_sms", _intercepted_send_sms))
    for setting in ("twilio_account_sid", "twilio_auth_token", "twilio_from_number"):
        stack.enter_context(patch.object(settings, setting, None))
    stack.enter_context(patch.object(search_knowledge_module, "_embed", _no_embedding))
    stack.enter_context(patch.object(BaseTool, "ainvoke", _recording_tool_ainvoke))
    return stack


@contextmanager
def neutralize_outbound() -> Iterator[OutboundRecorder]:
    """Block every outbound side effect for the duration of an eval run.

    Patches ``send_sms`` at its definition and at each module that imported it
    by name (tools/messaging.py, services/owner_notifications.py), and blanks
    the Twilio credentials as a second, independent layer — even an unpatched
    caller would hit ``send_sms``'s no-creds no-op. Knowledge-search embedding
    is disabled too (see module docstring). Safe to nest and to use from
    concurrent runs; each run gets its own recorder.
    """
    global _guard_depth, _guard_stack
    if _guard_depth == 0:
        _guard_stack = _apply_outbound_patches()
    _guard_depth += 1
    recorder = OutboundRecorder()
    token = _current_recorder.set(recorder)
    try:
        yield recorder
    finally:
        _current_recorder.reset(token)
        _guard_depth -= 1
        if _guard_depth == 0 and _guard_stack is not None:
            _guard_stack.close()
            _guard_stack = None


@contextmanager
def _model_override(llm_factory: Callable[[], BaseChatModel] | None) -> Iterator[None]:
    """Swap the agent's chat model for ``llm_factory()`` (scripted tests), or no-op.

    Process-wide patch: only for serial use (the golden tests), never from
    concurrent live runs — those always use the production model.
    """
    if llm_factory is None:
        yield
        return
    with patch.object(graph_module, "_build_llm", lambda model=None: llm_factory()):
        yield


@contextmanager
def patient_production_model() -> Iterator[None]:
    """Use the production agent model, with EVAL_LLM_MAX_RETRIES, for the whole process.

    For the eval CLI only (a process-wide patch applied once around all runs):
    the model, prompt, temperature and tools are exactly production's; only
    the client's retry budget for rate limits is raised.
    """
    production_build_llm = graph_module._build_llm

    def _build_with_retries(model: str | None = None) -> BaseChatModel:
        llm = production_build_llm(model).model_copy(update={"max_retries": EVAL_LLM_MAX_RETRIES})
        # ChatOpenAI builds its SDK clients at construction with the retry count
        # baked in, so a copied field alone changes nothing; rebuild the clients.
        # (ChatAnthropic reads max_retries lazily, so the copy is enough there.)
        root_client = getattr(llm, "root_client", None)
        root_async_client = getattr(llm, "root_async_client", None)
        if root_client is not None and root_async_client is not None:
            llm.root_client = root_client.with_options(max_retries=EVAL_LLM_MAX_RETRIES)
            llm.root_async_client = root_async_client.with_options(max_retries=EVAL_LLM_MAX_RETRIES)
            llm.client = llm.root_client.chat.completions
            llm.async_client = llm.root_async_client.chat.completions
        return llm

    with patch.object(graph_module, "_build_llm", _build_with_retries):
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


async def _tool_log_count(db: AsyncSession) -> int:
    """Number of tool_logs rows so far (the run's DB holds one business)."""
    return len((await db.execute(select(ToolLog.id))).all())


async def _tool_calls(db: AsyncSession, turn_ends: list[int]) -> list[ToolCallRecord]:
    """All tool_logs rows in insertion order, tagged with the turn they ran in.

    Args:
        db: The run's session.
        turn_ends: tool_logs row count after each turn, in turn order.
    """
    rows = (await db.execute(select(ToolLog))).scalars().all()
    records = []
    for index, row in enumerate(rows):
        turn = next((n + 1 for n, end in enumerate(turn_ends) if index < end), len(turn_ends))
        records.append(
            ToolCallRecord(
                tool=row.tool_name,
                input=row.input_json,
                output=row.output_json,
                error=row.error,
                turn=turn,
            )
        )
    return records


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
            result.prior_messages = [
                ("CUSTOMER" if m.sender_type == "customer" else "AGENT", m.body)
                for m in world.history
            ]
            session = ChatSession(db, world)
            # tool_logs row count after each turn, to tag tool calls with their turn.
            turn_ends: list[int] = []
            try:
                for _ in range(scenario.max_turns):
                    message = await driver.next_message(scenario, result.turns)
                    if message is None:
                        break
                    outbound.turn = len(result.turns) + 1
                    result.turns.append(await session.send(message))
                    turn_ends.append(await _tool_log_count(db))
            except Exception as exc:  # recorded, and the run is marked failed
                result.error = f"{type(exc).__name__}: {exc}"
            conversation = await db.get(Conversation, world.conversation_id)
            result.system_prompt = conversation.system_prompt if conversation else None
            result.tool_calls = await _tool_calls(db, turn_ends)
            result.sms_attempts = list(outbound.attempts)
            result.tool_returns = list(outbound.tool_returns)
            result.checks = await run_checks(
                db, scenario, world, [t.agent for t in result.turns], result.sms_attempts
            )
    result.usage = usage
    return result
