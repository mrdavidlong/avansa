"""Web chat running on Claude: what we send it, and how we read its replies.

Planned cases: which provider each setting picks; what a Claude request contains (no
temperature, low effort, room to think); what is marked for the repeated-text discount;
that Claude accepts a chat where fresh availability was fetched; what the agent did on
earlier messages, with none, one, several, failed and long results; replies made of text, thinking
and tool blocks; a reply with no text at all.
"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage

from app.agents import graph
from app.core.config import Settings, settings
from evals.harness import FixedTurnsDriver, run_scenario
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


async def test_later_turns_know_what_was_done_earlier() -> None:
    """Message 1: the agent looks something up and asks the team for help. On message 2
    it's told both really happened. Before this, Claude told customers it hadn't asked
    the team, and that correct answers it had looked up were unverified."""
    scenario = next(s for s in load_scenarios() if s.id == "out_of_knowledge_question")
    model = ScriptedChatModel(
        steps=[
            call_tools(
                tool_call("search_knowledge", query="warranty"),
                tool_call(
                    "handoff_to_human",
                    reason="Asks about the warranty",
                    trigger="customer_requested",
                ),
            ),
            say("I've asked the team."),
            say("You're welcome!"),
        ]
    )
    result = await run_scenario(
        scenario.model_copy(update={"fixed_turns": ["What's the warranty?", "Thanks!"]}),
        FixedTurnsDriver(),
        llm_factory=lambda: model,
    )

    assert result.error is None
    first_turn, second_turn = str(model.calls[0][1].content), str(model.calls[-1][1].content)
    assert "Actions you already took" not in first_turn
    assert "  - handoff_to_human: " in second_turn
    assert "  - search_knowledge: looked up 'warranty' before you answered" in second_turn


def _result(name: str, content: str, status: str = "success") -> ToolMessage:
    """What tool ``name`` sent back to the agent."""
    return ToolMessage(content=content, name=name, status=status, tool_call_id="1")


@pytest.mark.parametrize(
    ("messages", "expected"),
    [
        pytest.param([], [], id="nothing-happened"),
        pytest.param([AIMessage(content="Hi")], [], id="only-talked"),
        pytest.param([_result("get_availability", "3 slots")], [], id="slots-are-saved-elsewhere"),
        pytest.param(
            [
                call_tools({"name": "search_knowledge", "args": {"query": "hours"}, "id": "1"}),
                _result("search_knowledge", "a long article"),
            ],
            [{"tool": "search_knowledge", "result": "looked up 'hours' before you answered"}],
            id="search-keeps-the-question",
        ),
        pytest.param([_result("cancel_booking", "boom", "error")], [], id="crash-is-skipped"),
        pytest.param(
            [_result("create_lead", "Lead\n saved"), _result("cancel_booking", "Cancelled")],
            [
                {"tool": "create_lead", "result": "Lead saved"},
                {"tool": "cancel_booking", "result": "Cancelled"},
            ],
            id="two-in-order-on-one-line-each",
        ),
        pytest.param(
            [_result("create_lead", "x" * 500)],
            [{"tool": "create_lead", "result": "x" * 200}],
            id="long-result-is-cut",
        ),
    ],
)
def test_actions_taken(messages: list[BaseMessage], expected: list[dict[str, str]]) -> None:
    """Finished tool calls are remembered, shortened; crashed ones are not."""
    assert graph._actions_taken(messages) == expected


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
