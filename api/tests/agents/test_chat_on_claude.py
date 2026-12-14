"""Web chat running on Claude: what we send it, and how we read its replies.

Planned cases: which provider each setting picks; what a Claude request contains (no
temperature, low effort, room to think); what is marked for the repeated-text discount;
that Claude accepts a chat where fresh availability was fetched; a cancelled, and a
cancelled-then-rebooked, appointment in the saved state; replies made of text, thinking
and tool blocks; a reply with no text at all.
"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, SystemMessage
from sqlalchemy import select

from app.agents import graph
from app.core.config import Settings, settings
from app.models import Booking, Conversation
from evals.harness import FixedTurnsDriver, run_scenario, seed_world
from evals.isolated_db import isolated_session
from evals.schema import load_scenarios
from tests.golden.scripted_model import ScriptedChatModel, call_tools, say, tool_call

HAIKU = "claude-haiku-5-5"


@pytest.fixture
def chat_on_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only web chat on Claude Haiku 5.5, as planned for production."""
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "chat_llm_provider", "anthropic")
    monkeypatch.setattr(settings, "anthropic_chat_model", HAIKU)
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-test")
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")


@pytest.mark.parametrize(
    ("llm_provider", "chat_llm_provider", "expected"),
    [
        pytest.param("openai", None, ("gpt-4o", "gpt-4o-mini"), id="chat-follows-openai"),
        pytest.param("openai", "anthropic", (HAIKU, "gpt-4o-mini"), id="only-chat-on-claude"),
        pytest.param(
            "anthropic", None, (HAIKU, "claude-haiku-4-5-20251001"), id="chat-follows-claude"
        ),
        pytest.param(
            "anthropic",
            "openai",
            ("gpt-4o", "claude-haiku-4-5-20251001"),
            id="only-chat-on-openai",
        ),
    ],
)
def test_chat_provider_moves_only_web_chat(
    llm_provider: Any, chat_llm_provider: Any, expected: tuple[str, str]
) -> None:
    """CHAT_LLM_PROVIDER picks web chat's model; phone and background keep following
    LLM_PROVIDER. Unset, web chat follows LLM_PROVIDER too."""
    config = Settings(
        _env_file=None,
        llm_provider=llm_provider,
        chat_llm_provider=chat_llm_provider,
        openai_chat_model="gpt-4o",
        openai_voice_model="gpt-4o-mini",
        openai_background_model="gpt-4o-mini",
        anthropic_chat_model=HAIKU,
        anthropic_voice_model="claude-haiku-4-5-20251001",
        anthropic_background_model="claude-haiku-4-5-20251001",
    )
    chat, rest = expected
    assert config.chat_model == chat
    assert (config.voice_model, config.background_model) == (rest, rest)


def test_background_work_stays_on_openai(chat_on_claude: None) -> None:
    """Web chat on Claude: scoring and other background work still gets an OpenAI model."""
    assert isinstance(graph._build_llm(), ChatAnthropic)
    assert type(graph._build_llm(model=settings.background_model)).__name__ == "ChatOpenAI"


@pytest.mark.parametrize(
    ("model_name", "effort"),
    [
        pytest.param(HAIKU, "low", id="haiku-5-5-thinks-a-little"),
        # Claude rejects the setting on this older model.
        pytest.param("claude-haiku-4-5-20251001", None, id="haiku-4-5-has-no-effort-setting"),
    ],
)
def test_claude_request_settings(model_name: str, effort: str | None, chat_on_claude: None) -> None:
    """A Claude request has no temperature (Claude 5 rejects it), room to think and
    answer, the discount turned on, and an effort level only where it's accepted."""
    payload = graph._build_llm(model=model_name)._get_request_payload("hello")

    assert payload.get("temperature") is None
    assert payload["max_tokens"] == 4096
    assert payload["cache_control"] == {"type": "ephemeral"}
    assert payload.get("output_config", {}).get("effort") == effort


async def test_claude_discount_covers_the_fixed_prompt_only(chat_on_claude: None) -> None:
    """One chat turn: the fixed instructions are marked for the discount, and the time
    after them is not, or every new message would pay full price."""
    scenario = next(s for s in load_scenarios() if s.id == "none_mode_message_taker")
    model = ScriptedChatModel(steps=[say("Hi! What's going on?")])
    await run_scenario(
        scenario.model_copy(update={"fixed_turns": ["Hello"]}),
        FixedTurnsDriver(),
        llm_factory=lambda: model,
    )

    system = graph._build_llm()._get_request_payload(model.calls[0])["system"]
    assert [("cache_control" in block) for block in system] == [True, False]
    assert "Mike's HVAC" in system[0]["text"]
    assert system[1]["text"].startswith("Today is")


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
async def test_fresh_availability_goes_before_the_chat(
    provider: str, chat_on_claude: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The customer adds a day after slots were offered, so code fetches new ones. The
    result is sent before the chat, not inside it: Claude refuses a system message in
    the middle. It's also in the saved prompt that the judge reads."""
    monkeypatch.setattr(settings, "chat_llm_provider", provider)
    monkeypatch.setattr(
        graph, "_availability_refinement_from_message", lambda *_: ("AC Repair", "tomorrow")
    )
    monkeypatch.setattr(graph, "_format_near_time_availability_reply", lambda *_: None)
    monkeypatch.setattr(graph, "_format_near_time_reply_from_state", lambda *_: None)
    scenario = next(s for s in load_scenarios() if s.id == "calendar_booking_happy_path")
    model = ScriptedChatModel(steps=[say("Sure."), say("Here are some times.")])
    result = await run_scenario(
        scenario.model_copy(update={"fixed_turns": ["Hi", "What about tomorrow?"]}),
        FixedTurnsDriver(),
        llm_factory=lambda: model,
    )

    assert result.error is None
    newest_call = model.calls[-1]
    are_system = [isinstance(m, SystemMessage) for m in newest_call]
    assert are_system[:2] == [True, True]
    assert not any(are_system[2:])
    assert "Fresh availability was fetched" in str(newest_call[1].content)
    assert "Fresh availability was fetched" in str(result.system_prompt)
    graph._build_llm()._get_request_payload(newest_call)  # raises if Claude would refuse it


@pytest.mark.parametrize(
    ("rebooked", "expected", "unexpected"),
    [
        pytest.param(False, "is already cancelled", "confirmed booking", id="cancelled"),
        pytest.param(
            True, "confirmed booking", "is already cancelled", id="cancelled-then-rebooked"
        ),
    ],
)
async def test_saved_state_after_a_cancellation(
    rebooked: bool, expected: str, unexpected: str
) -> None:
    """After a cancellation the agent is told it happened, so it doesn't deny it. If the
    customer then booked again, only the new appointment is mentioned."""
    scenario = next(s for s in load_scenarios() if s.id == "calendar_cancel")
    async with isolated_session() as db:
        world = await seed_world(db, scenario)
        conversation = await db.get(Conversation, world.conversation_id)
        assert conversation is not None
        booking = (await db.execute(select(Booking))).scalar_one()
        conversation.lead_id = booking.lead_id
        booking.status = "cancelled"
        if rebooked:
            # Earlier than the cancelled one, so the date alone would pick the wrong one.
            length = booking.end_time - booking.start_time
            db.add(
                Booking(
                    business_id=booking.business_id,
                    lead_id=booking.lead_id,
                    customer_id=booking.customer_id,
                    service_id=booking.service_id,
                    provider_id=booking.provider_id,
                    start_time=booking.start_time - length,
                    end_time=booking.start_time,
                    status="scheduled",
                )
            )
        await db.flush()
        state = await graph._build_conversation_state_prompt(
            business_id=str(world.business_id), conversation_id=str(world.conversation_id), db=db
        )

    assert state is not None
    assert expected in state
    assert unexpected not in state


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("Hi there", "Hi there", id="plain-text"),
        pytest.param(
            [
                {"type": "thinking", "thinking": "", "signature": "x"},
                {"type": "text", "text": "Hi"},
            ],
            "Hi",
            id="thinking-then-text",
        ),
        pytest.param(
            [{"type": "thinking", "thinking": "hmm", "signature": "x"}], "", id="thinking"
        ),
        pytest.param(
            [{"type": "tool_use", "id": "1", "name": "create_lead", "input": {}}],
            "",
            id="tool-call",
        ),
        pytest.param([], "", id="nothing"),
    ],
)
def test_extract_text(content: Any, expected: str) -> None:
    """Only the words meant for the customer come out: never thinking or tool details."""
    assert graph._extract_text(content) == expected


async def test_reply_without_text_asks_the_customer_to_repeat() -> None:
    """The model thinks and stops without answering: the customer is asked to say it
    again, instead of seeing a blank bubble or the model's internals."""
    scenario = next(s for s in load_scenarios() if s.id == "none_mode_message_taker")
    thinking_only = AIMessage(
        content=[{"type": "thinking", "thinking": "secret", "signature": "x"}],
        response_metadata={"stop_reason": "max_tokens"},
    )
    model = ScriptedChatModel(
        steps=[call_tools(tool_call("search_knowledge", query="prices")), thinking_only]
    )
    result = await run_scenario(
        scenario.model_copy(update={"fixed_turns": ["How much?"]}),
        FixedTurnsDriver(),
        llm_factory=lambda: model,
    )

    assert result.error is None
    assert result.turns[0].agent == graph._EMPTY_REPLY_FALLBACK
