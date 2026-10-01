"""Offline tests for the simulated customer's stop rules (no network).

Planned cases:
- is_sign_off: short thanks/goodbye lines are sign-offs; questions, lines with
  new facts (digits), long messages and plain answers are not;
- after the agent answers a sign-off the simulator ends without calling its model;
- otherwise the model is asked, and its stop token ends the conversation.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from evals.harness import Turn
from evals.schema import load_scenarios
from evals.simulator import STOP_TOKEN, SimulatedCustomer, is_sign_off

SCENARIO = next(s for s in load_scenarios() if s.id == "none_mode_message_taker")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Thank you! You too!", True),
        ("Thanks again! Have a great day!", True),
        ("ok bye", True),
        ("Thanks! Take care!", True),
        ("Thanks, and do you also do duct cleaning?", False),
        ("Thanks — my number is 425-555-0202.", False),
        ("My furnace is making a banging noise when it starts up.", False),
        ("", False),
        (
            "Thank you so much, I really appreciate all of your help with getting "
            "this sorted out today because it has been a long week",
            False,
        ),
    ],
)
def test_is_sign_off(message: str, expected: bool) -> None:
    assert is_sign_off(message) is expected


class _ScriptedModel:
    """Stands in for the simulator's chat model and counts calls."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls = 0

    async def ainvoke(self, _messages: Any) -> AIMessage:
        self.calls += 1
        return AIMessage(content=self.reply)


async def test_conversation_ends_once_the_agent_answered_a_sign_off() -> None:
    model = _ScriptedModel("Thanks again!")
    customer = SimulatedCustomer(model=cast(BaseChatModel, model))
    turns = [Turn(customer="Thank you! You too!", agent="Have a great day!", latency_ms=1.0)]

    assert await customer.next_message(SCENARIO, turns) is None
    assert model.calls == 0


@pytest.mark.parametrize(
    ("reply", "expected"), [("It's banging.", "It's banging."), (STOP_TOKEN, None)]
)
async def test_model_decides_when_the_last_line_was_not_a_sign_off(
    reply: str, expected: str | None
) -> None:
    model = _ScriptedModel(reply)
    customer = SimulatedCustomer(model=cast(BaseChatModel, model))
    turns = [Turn(customer="My furnace is loud.", agent="What does it sound like?", latency_ms=1.0)]

    assert await customer.next_message(SCENARIO, turns) == expected
    assert model.calls == 1
