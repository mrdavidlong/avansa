"""Emergency safety words the agent writes must reach the web chat customer.

Found 2026-12-13: on a gas smell the agent wrote the safety instruction in the same
step that alerted the team. Only the last message of a turn is sent, so the customer
got "I've flagged this as urgent" and never the instruction to leave the building.

Planned cases: words written next to a tool call are put first in the reply; words
already in the reply aren't repeated; curly quotes and line breaks still match;
filler next to a tool call stays hidden; no business means the universal rules; a
full chat turn through the real agent.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, BaseMessage

from app.agents.graph import _with_dropped_safety_words
from app.models import Business
from evals.harness import FixedTurnsDriver, run_scenario
from evals.schema import load_scenarios
from tests.golden.scripted_model import ScriptedChatModel, say, tool_call

GAS = (
    "If you smell gas, please leave the building now. Don't use light switches or anything "
    "that could make a spark, and call your gas company or 911 once you're outside."
)
CALL_911 = "Please call 911 right now."
REPLY = "I've flagged this as urgent."


def _with_tool(text: str) -> AIMessage:
    """Text the agent wrote in the same step as alerting the team."""
    alert = tool_call("handoff_to_human", reason="gas smell", trigger="emergency")
    return AIMessage(content=text, tool_calls=[alert])


@pytest.mark.parametrize(
    ("messages", "reply", "expected"),
    [
        pytest.param(
            [_with_tool(GAS), say(REPLY)], REPLY, f"{GAS}\n\n{REPLY}", id="written-then-dropped"
        ),
        pytest.param(
            [_with_tool(GAS), say(f"{GAS} {REPLY}")],
            f"{GAS} {REPLY}",
            f"{GAS} {REPLY}",
            id="already-in-the-reply",
        ),
        pytest.param(
            [_with_tool(GAS.replace("'", "\u2019").replace(". ", ".\n")), say(REPLY)],
            REPLY,
            f"{GAS}\n\n{REPLY}",
            id="curly-quotes-and-line-breaks",
        ),
        pytest.param(
            [_with_tool(f"{CALL_911} {GAS}"), say(REPLY)],
            REPLY,
            f"{CALL_911}\n\n{GAS}\n\n{REPLY}",
            id="two-instructions",
        ),
        pytest.param(
            [_with_tool("Let me alert the team."), say(REPLY)],
            REPLY,
            REPLY,
            id="filler-stays-hidden",
        ),
        pytest.param([say(REPLY)], REPLY, REPLY, id="no-tool-call"),
    ],
)
def test_dropped_safety_words_are_put_back(
    messages: list[BaseMessage], reply: str, expected: str
) -> None:
    """An HVAC business: safety words missing from the reply are added at its start, once."""
    business = Business(name="Mike's HVAC", vertical="hvac", settings_json={})
    assert _with_dropped_safety_words(reply, messages, business) == expected


def test_without_a_business_only_universal_words_apply() -> None:
    """No business found: "call 911" is still put back, and the HVAC gas words aren't."""
    messages = [_with_tool(f"{CALL_911} {GAS}"), say(REPLY)]
    assert _with_dropped_safety_words(REPLY, messages, None) == f"{CALL_911}\n\n{REPLY}"


async def test_gas_smell_reply_starts_with_the_safety_words() -> None:
    """The production failure, replayed: the agent writes the gas instruction while
    alerting the team, then only "flagged as urgent". The customer sees both."""
    scenario = next(s for s in load_scenarios() if s.id == "component_emergency_gas_escalates")
    model = ScriptedChatModel(steps=[_with_tool(GAS), say(REPLY)])
    result = await run_scenario(
        scenario.model_copy(update={"fixed_turns": scenario.fixed_turns[:1]}),
        FixedTurnsDriver(),
        llm_factory=lambda: model,
    )

    assert result.error is None
    assert result.turns[0].agent == f"{GAS}\n\n{REPLY}"
