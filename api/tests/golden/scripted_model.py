"""A fake chat model that plays back pre-chosen decisions through the real agent graph.

Used by the T2a golden tests (docs/EVALS.md): the *model's* choices are
scripted, everything downstream — LangGraph's ReAct loop, tool dispatch, the
real tools, DB writes, prompt rendering, history replay — is production code.
That answers "if the model decides X, does the system do the right thing?"
deterministically and for free.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr

# One scripted model response: a fixed message, or a function of the messages
# the model was sent (so a step can read an earlier tool result, e.g. a slot).
ScriptStep = AIMessage | Callable[[list[BaseMessage]], AIMessage]

_call_ids = itertools.count(1)
_SLOT_RE = re.compile(r"provider_id=(?P<provider_id>[0-9a-f-]{36}) \| start_time=(?P<start>\S+)")


class ScriptExhaustedError(AssertionError):
    """The agent asked the model for more responses than the script provides."""


def tool_call(name: str, **args: Any) -> dict[str, Any]:
    """Build one tool-call dict for an AIMessage."""
    return {"name": name, "args": args, "id": f"call_{next(_call_ids)}", "type": "tool_call"}


def call_tools(*calls: dict[str, Any]) -> AIMessage:
    """An assistant message that calls one or more tools (in parallel, if several)."""
    return AIMessage(content="", tool_calls=list(calls))


def say(text: str) -> AIMessage:
    """A final assistant reply with no tool calls (ends the agent's turn)."""
    return AIMessage(content=text)


def last_tool_result(messages: list[BaseMessage], tool_name: str) -> str:
    """Content of the most recent ToolMessage from ``tool_name``."""
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and message.name == tool_name:
            return str(message.content)
    raise AssertionError(f"no {tool_name} result in the messages sent to the model")


def first_offered_slot(messages: list[BaseMessage]) -> tuple[str, str]:
    """(provider_id, ISO start_time) of the most recently offered first slot.

    Looks at this turn's get_availability result first, then at the system
    prompt's "Current conversation state" block — which is how the real model
    sees slots offered on an earlier turn (tool results aren't replayed as
    history; graph._build_conversation_state_prompt carries them over).
    """
    for message in reversed(messages):
        is_slot_source = isinstance(message, ToolMessage | SystemMessage)
        match = _SLOT_RE.search(str(message.content)) if is_slot_source else None
        if match is not None:
            return match["provider_id"], match["start"]
    raise AssertionError("no offered slot in this turn's tool results or conversation state")


class ScriptedChatModel(BaseChatModel):
    """Returns the next scripted step on every call, across all agent turns.

    ``bind_tools`` is a pass-through: the script already knows which tools to
    call, and the real graph still validates and executes them.
    """

    # list[ScriptStep]; typed Any because pydantic would try to coerce a
    # callable step into an AIMessage and crash inside AIMessage's validator.
    steps: list[Any]
    # Every message list the model was sent, one per call — lets tests assert on
    # what the agent actually saw (system prompt, replayed history, tool results).
    _calls: list[list[BaseMessage]] = PrivateAttr(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    @property
    def calls(self) -> list[list[BaseMessage]]:
        """Message lists received so far, oldest first."""
        return self._calls

    def bind_tools(self, tools: Sequence[Any], **_kwargs: Any) -> ScriptedChatModel:  # type: ignore[override]
        """Accept the agent's tools without changing behavior."""
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **_kwargs: Any,
    ) -> ChatResult:
        index = len(self._calls)
        self._calls.append(list(messages))
        if index >= len(self.steps):
            raise ScriptExhaustedError(
                f"model called {index + 1} times but the script has {len(self.steps)} steps"
            )
        step = self.steps[index]
        message = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=message)])
