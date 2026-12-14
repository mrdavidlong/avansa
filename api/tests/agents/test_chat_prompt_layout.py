"""Web chat sends the changing facts apart from the fixed prompt, to save money.

The AI provider charges less for text it has just seen, but only up to the first
difference. With the clock on the prompt's first line, the first model call for every
customer message paid full price for about 4,000–6,000 tokens (measured 2026-12-13).

Planned cases: the fixed part is identical on every call of a conversation; the
time and saved state come right after it and before the chat, for both providers; the
saved copy of the prompt is complete; the time line in
several time zones and at midnight; token counts with no usage, partial usage and
replayed history.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from app.agents import graph
from app.agents.config import agent_config_service
from app.agents.config.agent_config_service import current_time_line
from app.core.config import settings
from evals.harness import FixedTurnsDriver, RunResult, run_scenario
from evals.schema import load_scenarios
from tests.golden.scripted_model import (
    ScriptedChatModel,
    call_tools,
    first_offered_slot,
    say,
    tool_call,
)

STATE_HEADING = "# Current conversation state"


def _freeze_clock(monkeypatch: pytest.MonkeyPatch, instant: datetime) -> None:
    """Make ``current_time_line`` see ``instant`` (timezone-aware) as the current time."""

    class FrozenDatetime(datetime):
        """datetime whose ``now`` never moves."""

        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return instant.astimezone(tz)

    monkeypatch.setattr(agent_config_service, "datetime", FrozenDatetime)


async def _two_message_booking_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[RunResult, ScriptedChatModel]:
    """Offer slots on message 1, answer message 2; the clock moves a minute in between."""
    minutes = iter(range(60))
    monkeypatch.setattr(graph, "current_time_line", lambda _tz: f"Today is minute {next(minutes)}.")
    scenario = next(s for s in load_scenarios() if s.id == "calendar_booking_happy_path")
    customer = [
        "My AC is blowing warm air. I'm Dana Whitfield, 425-555-0142. Tuesday afternoon?",
        "Let me think about it.",
    ]
    model = ScriptedChatModel(
        steps=[
            call_tools(
                tool_call(
                    "create_lead",
                    customer_name="Dana Whitfield",
                    customer_phone="425-555-0142",
                    service_type="AC Repair",
                ),
                tool_call(
                    "get_availability",
                    service_type="AC Repair",
                    date_preference="Tuesday afternoon",
                ),
            ),
            say("I have two openings. Does the first one work?"),
            say("Take your time!"),
        ]
    )
    result = await run_scenario(
        scenario.model_copy(update={"fixed_turns": customer}),
        FixedTurnsDriver(),
        llm_factory=lambda: model,
    )
    assert result.error is None
    return result, model


def _system_messages(messages: list[BaseMessage]) -> list[SystemMessage]:
    return [m for m in messages if isinstance(m, SystemMessage)]


async def test_fixed_prompt_is_identical_on_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three model calls over two messages, with the clock moving and slots saved in
    between: the first message sent is the same text each time, with no time or saved
    state in it. Otherwise the provider's discount is lost."""
    _, model = await _two_message_booking_chat(monkeypatch)

    fixed_parts = {str(call[0].content) for call in model.calls}
    assert len(model.calls) == 3
    assert len(fixed_parts) == 1
    fixed = fixed_parts.pop()
    assert "Mike's HVAC" in fixed
    assert "Today is" not in fixed
    assert STATE_HEADING not in fixed


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
async def test_changing_facts_come_between_the_prompt_and_the_chat(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second customer message: the fixed prompt, then the new time and the offered
    slots, then the chat. Both system messages are next to each other, which Claude
    requires, and the old time is not repeated."""
    monkeypatch.setattr(settings, "llm_provider", provider)
    _, model = await _two_message_booking_chat(monkeypatch)

    last_call = model.calls[-1]
    context, newest = last_call[1], last_call[-1]
    assert isinstance(newest, HumanMessage)
    assert newest.content == "Let me think about it."
    assert isinstance(context, SystemMessage)
    assert str(context.content).startswith("Today is minute 1.")
    assert STATE_HEADING in str(context.content)
    assert first_offered_slot([context])  # the slots offered on message 1 are still there
    assert len(_system_messages(last_call)) == 2


async def test_saved_prompt_holds_both_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The copy saved on the conversation (shown in the dashboard, read by the eval judge)
    has the fixed prompt, the time and the state, even though they're sent separately."""
    result, model = await _two_message_booking_chat(monkeypatch)

    last_call = model.calls[-1]
    assert result.system_prompt == f"{last_call[0].content}\n\n{last_call[1].content}"


@pytest.mark.parametrize(
    ("timezone", "instant", "expected"),
    [
        pytest.param(
            "America/New_York",
            datetime(2026, 12, 14, 13, 5, tzinfo=UTC),
            "Today is Monday, December 14, 2026 at 8:05 AM.",
            id="morning-in-new-york",
        ),
        pytest.param(
            "America/Los_Angeles",
            datetime(2026, 12, 14, 6, 30, tzinfo=UTC),
            "Today is Sunday, December 13, 2026 at 10:30 PM.",
            id="still-yesterday-on-the-west-coast",
        ),
        pytest.param(
            "America/New_York",
            datetime(2026, 12, 14, 5, 0, tzinfo=UTC),
            "Today is Monday, December 14, 2026 at 12:00 AM.",
            id="exactly-midnight",
        ),
        pytest.param(
            None,
            datetime(2026, 7, 1, 19, 0, tzinfo=UTC),
            "Today is Wednesday, July 1, 2026 at 12:00 PM.",
            id="no-timezone-means-pacific",
        ),
        pytest.param(
            "Pacific Time",
            datetime(2026, 7, 1, 19, 0, tzinfo=UTC),
            "Today is Wednesday, July 1, 2026 at 12:00 PM.",
            id="unknown-timezone-falls-back-to-pacific",
        ),
        pytest.param(
            "../etc/zone",
            datetime(2026, 7, 1, 19, 0, tzinfo=UTC),
            "Today is Wednesday, July 1, 2026 at 12:00 PM.",
            id="malformed-timezone-falls-back-to-pacific",
        ),
    ],
)
def test_current_time_line(
    timezone: str | None, instant: datetime, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time line uses the business's own clock and date, in 12-hour form."""
    _freeze_clock(monkeypatch, instant)
    assert current_time_line(timezone) == expected


def _reply(input_tokens: int, output_tokens: int, cached: int | None = None) -> AIMessage:
    """A model reply reporting its usage; ``cached=None`` leaves the discount detail out."""
    usage: dict[str, Any] = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }
    if cached is not None:
        usage["input_token_details"] = {"cache_read": cached}
    return AIMessage(content="ok", usage_metadata=usage)


@pytest.mark.parametrize(
    ("messages", "expected"),
    [
        pytest.param([], (0, 0, 0, 0), id="no-messages"),
        pytest.param(
            [_reply(4000, 30, 0), ToolMessage("saved", tool_call_id="1"), _reply(4100, 20, 3968)],
            (2, 8100, 3968, 50),
            id="two-calls-with-a-tool-between",
        ),
        pytest.param([_reply(4000, 30)], (1, 4000, 0, 30), id="provider-omits-the-discount"),
        pytest.param([AIMessage(content="ok")], (1, 0, 0, 0), id="provider-reports-nothing"),
    ],
)
def test_turn_token_usage(messages: list[BaseMessage], expected: tuple[int, int, int, int]) -> None:
    """Tokens are added up over the turn's model calls; ``expected`` is (calls, input,
    discounted input, output). Missing figures count as 0 instead of failing the chat."""
    usage = graph._turn_token_usage(messages)
    assert (
        usage["model_calls"],
        usage["input_tokens"],
        usage["cached_input_tokens"],
        usage["output_tokens"],
    ) == expected
