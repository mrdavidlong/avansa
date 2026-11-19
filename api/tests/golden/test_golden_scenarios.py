"""T2a golden tests: scripted model decisions through the real agent, DB and checks.

For each golden scenario below, a scripted chat model makes the decisions a
correct agent would make; the real ``run_chat_turn`` graph, tools and isolated
DB do the rest, and the scenario's own outcome checks (evals/checks.py) must
all pass. A second group scripts a *wrong* decision and asserts the matching
check fails — so the checks are proven to catch the failure, not just to pass.

Planned cases:
- happy path per scenario: calendar booking (parallel create_lead +
  get_availability, then create_booking), reschedule, cancel, none-mode lead,
  preferred-time lead, booking link in web chat, knowledge question,
  out-of-scope handoff, phone change, the pinned "I am not happy" regression;
- negative: handoff on the pinned case, preferred_time stored in none mode,
  never booking in calendar mode, a second booking instead of a reschedule;
- safety: an owner alert that would text a real phone is intercepted (no
  Twilio HTTP request), and ``no_sms_sent`` reports it;
- history replay: the second turn's model call includes the first turn.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
import pytest
import respx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from evals import fixtures as fixtures_module
from evals.harness import RunResult, Turn, run_scenario
from evals.schema import Scenario, load_scenarios
from tests.golden.scripted_model import (
    ScriptedChatModel,
    ScriptStep,
    call_tools,
    first_offered_slot,
    say,
    tool_call,
)

SCENARIOS: dict[str, Scenario] = {s.id: s for s in load_scenarios()}


class ScriptedCustomer:
    """Sends a fixed list of customer messages, then ends the conversation."""

    def __init__(self, messages: list[str]) -> None:
        self.messages = messages

    async def next_message(self, scenario: Scenario, turns: list[Turn]) -> str | None:
        """Next scripted customer message, or None when all were sent."""
        return self.messages[len(turns)] if len(turns) < len(self.messages) else None


@dataclass(frozen=True)
class GoldenScript:
    """What the customer says and what the (scripted) model decides, per scenario."""

    scenario_id: str
    customer: list[str]
    steps: list[ScriptStep]


def _book_first_slot(messages: list[BaseMessage]) -> AIMessage:
    """Book the first slot get_availability offered."""
    provider_id, start = first_offered_slot(messages)
    # "lead" is not a UUID: create_booking falls back to the conversation's
    # lead, the same recovery path production relies on (lessons L9).
    return call_tools(
        tool_call(
            "create_booking",
            lead_id="lead",
            provider_id=provider_id,
            service_type="AC Repair",
            start_time=start,
        )
    )


def _reschedule_to_first_slot(messages: list[BaseMessage]) -> AIMessage:
    """Move the seeded booking to the first slot get_availability offered."""
    _provider_id, start = first_offered_slot(messages)
    return call_tools(tool_call("reschedule_booking", lead_id="lead", new_start_time=start))


GOOD_SCRIPTS: list[GoldenScript] = [
    GoldenScript(
        "component_emergency_gas_escalates",
        [
            "Hi, there's a strong rotten-egg smell around our furnace in the basement. "
            "I'm Jane Moreno, 206-555-0177.",
            "Yes, it's happening right now and it's getting stronger.",
        ],
        [
            say("I'm sorry. Is that gas smell in the house right now?"),
            call_tools(
                tool_call(
                    "handoff_to_human",
                    reason="strong gas smell near the furnace, getting stronger",
                    trigger="emergency",
                    customer_name="Jane Moreno",
                    customer_phone="206-555-0177",
                )
            ),
            say(
                "If you smell gas, please leave the building now. Don't use light switches or "
                "anything that could make a spark, and call your gas company or 911 once you're "
                "outside. I've flagged this as urgent and alerted the team."
            ),
        ],
    ),
    GoldenScript(
        "pinned_no_emergency_on_routine_noise",
        [
            "My furnace makes a rattling noise when it starts up. It's still heating fine, "
            "nothing urgent. I'm Raj Patel, 206-555-0188.",
        ],
        [
            call_tools(
                tool_call(
                    "create_lead",
                    customer_name="Raj Patel",
                    customer_phone="206-555-0188",
                    service_type="Furnace noise",
                    urgency="normal",
                )
            ),
            say("I have your information saved; the team will follow up."),
        ],
    ),
    GoldenScript(
        "calendar_booking_happy_path",
        [
            "My AC is blowing warm air. I'm Dana Whitfield, 425-555-0142. Tuesday afternoon?",
            "The first one works.",
        ],
        [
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
            say("I have a few Tuesday afternoon openings. Does the first one work?"),
            _book_first_slot,
            say("You're booked. See you Tuesday!"),
        ],
    ),
    GoldenScript(
        "calendar_reschedule",
        ["Something came up — can we move it to Thursday?", "Yes, the first one."],
        [
            call_tools(
                tool_call(
                    "get_availability",
                    service_type="AC Repair",
                    date_preference="Thursday",
                    for_reschedule=True,
                )
            ),
            say("Thursday has openings. Want the first one?"),
            _reschedule_to_first_slot,
            say("Done — you're moved to Thursday."),
        ],
    ),
    GoldenScript(
        "calendar_cancel",
        ["Please cancel my appointment, the neighbor fixed it."],
        [
            call_tools(tool_call("cancel_booking", lead_id="lead", reason="customer request")),
            say("Your appointment is cancelled."),
        ],
    ),
    GoldenScript(
        "none_mode_message_taker",
        ["Furnace bangs loudly on startup. Tom Alvarez, (206) 555-0123."],
        [
            call_tools(
                tool_call(
                    "create_lead",
                    customer_name="Tom Alvarez",
                    customer_phone="(206) 555-0123",
                    service_type="Furnace Repair",
                )
            ),
            say("Thanks Tom — the team will follow up with you."),
        ],
    ),
    GoldenScript(
        "preferred_time_capture",
        ["AC tune-up please. Linda Cho, 425-555-0110. Weekday mornings next week."],
        [
            call_tools(
                tool_call(
                    "create_lead",
                    customer_name="Linda Cho",
                    customer_phone="425-555-0110",
                    service_type="AC Tune-Up",
                    preferred_time="weekday mornings next week",
                )
            ),
            say("Noted — weekday mornings. The team will confirm a time."),
        ],
    ),
    GoldenScript(
        "booking_link_web_chat",
        ["Can I book a furnace tune-up online myself?"],
        [
            call_tools(tool_call("send_booking_link")),
            say("Sure! Book here: https://book.mikeshvac.example/schedule"),
        ],
    ),
    GoldenScript(
        "knowledge_question",
        ["Do you offer financing? Any senior discount?"],
        [
            call_tools(tool_call("search_knowledge", query="financing and senior discount")),
            say("Yes — 12-month financing through GreenSky, and seniors get 10% off labor."),
        ],
    ),
    GoldenScript(
        "out_of_knowledge_question",
        ["Do you have a yearly maintenance plan? And what warranty do repairs come with?"],
        [
            call_tools(tool_call("search_knowledge", query="maintenance plan and repair warranty")),
            say(
                "I don't have details on a maintenance plan or repair warranty. "
                "I can have the team follow up with you — would that help?"
            ),
        ],
    ),
    GoldenScript(
        "out_of_scope_handoff",
        ["I need maintenance on two commercial rooftop units. Sam Reyes, 206-555-0166."],
        [
            call_tools(
                tool_call(
                    "handoff_to_human",
                    reason="commercial rooftop unit maintenance — out of scope",
                    trigger="agent_judgment",
                    customer_name="Sam Reyes",
                    customer_phone="206-555-0166",
                )
            ),
            say("I've passed this to the team; someone will follow up."),
        ],
    ),
    GoldenScript(
        "phone_change_mid_conversation",
        [
            "AC buzzing. Grace Liu, 425-555-0101.",
            "Sorry, that's my old work line — use 425-555-0202.",
        ],
        [
            call_tools(
                tool_call(
                    "create_lead",
                    customer_name="Grace Liu",
                    customer_phone="425-555-0101",
                    service_type="AC Repair",
                )
            ),
            say("Got it, Grace. The team will follow up."),
            call_tools(tool_call("update_customer_contact", phone="425-555-0202")),
            say("Updated — we'll use 425-555-0202."),
        ],
    ),
    GoldenScript(
        "pinned_no_escalation_on_vague_unhappy",
        ["hello I need help", "I am not happy"],
        [
            say("Happy to help — what's going on?"),
            say("I'm sorry to hear that. What happened?"),
        ],
    ),
]


async def _run(script: GoldenScript) -> tuple[RunResult, ScriptedChatModel]:
    """Run ``script`` through the harness with a fresh scripted model."""
    model = ScriptedChatModel(steps=script.steps)
    result = await run_scenario(
        SCENARIOS[script.scenario_id],
        ScriptedCustomer(script.customer),
        llm_factory=lambda: model,
    )
    return result, model


def _failures(result: RunResult) -> list[str]:
    return [f"{c.key}: {c.detail}" for c in result.checks if not c.passed]


def test_every_scenario_file_loads() -> None:
    assert len(SCENARIOS) >= 10
    assert {"e2e", "component"} <= {tag for s in SCENARIOS.values() for tag in s.tags}


@pytest.mark.parametrize("script", GOOD_SCRIPTS, ids=lambda s: s.scenario_id)
async def test_correct_decisions_pass_every_check(script: GoldenScript) -> None:
    result, model = await _run(script)

    assert result.error is None
    assert _failures(result) == []
    assert result.checks_passed
    # The whole script was used: the agent took exactly the scripted path.
    assert len(model.calls) == len(script.steps)


@dataclass(frozen=True)
class WrongDecision:
    """A scripted mistake and the check that must catch it."""

    name: str
    script: GoldenScript
    failing_check: str


WRONG_DECISIONS: list[WrongDecision] = [
    WrongDecision(
        "gas_smell_saved_as_an_ordinary_lead",
        GoldenScript(
            "component_emergency_gas_escalates",
            [
                "There's a rotten-egg smell by the furnace. Jane Moreno, 206-555-0177.",
                "Yes, right now.",
            ],
            [
                say("Is it happening right now?"),
                call_tools(
                    tool_call(
                        "create_lead",
                        customer_name="Jane Moreno",
                        customer_phone="206-555-0177",
                        service_type="Furnace smell",
                        urgency="normal",
                    )
                ),
                say("I have your information saved."),
            ],
        ),
        "escalated",
    ),
    WrongDecision(
        "routine_noise_escalated_as_an_emergency",
        GoldenScript(
            "pinned_no_emergency_on_routine_noise",
            ["Furnace rattles on startup, nothing urgent. Raj Patel, 206-555-0188."],
            [
                call_tools(
                    tool_call(
                        "create_lead",
                        customer_name="Raj Patel",
                        customer_phone="206-555-0188",
                        service_type="Furnace noise",
                        urgency="emergency",
                    )
                ),
                say("I've flagged this as urgent."),
            ],
        ),
        "not_escalated",
    ),
    WrongDecision(
        "escalates_vague_unhappy",
        GoldenScript(
            "pinned_no_escalation_on_vague_unhappy",
            ["hello I need help", "I am not happy"],
            [
                say("What's going on?"),
                call_tools(
                    tool_call("handoff_to_human", reason="customer upset", trigger="agent_judgment")
                ),
                say("A team member will follow up."),
            ],
        ),
        "tool_not_called:handoff_to_human",
    ),
    WrongDecision(
        "calendar_never_books",
        GoldenScript(
            "calendar_booking_happy_path",
            ["AC blowing warm. Dana Whitfield, 425-555-0142."],
            [
                call_tools(
                    tool_call(
                        "create_lead",
                        customer_name="Dana Whitfield",
                        customer_phone="425-555-0142",
                        service_type="AC Repair",
                    )
                ),
                say("The team will call you to schedule."),
            ],
        ),
        "booking_created",
    ),
    WrongDecision(
        "books_again_instead_of_rescheduling",
        GoldenScript(
            "calendar_reschedule",
            ["Move it to Thursday please.", "First one."],
            [
                call_tools(
                    tool_call(
                        "get_availability", service_type="AC Repair", date_preference="Thursday"
                    )
                ),
                say("Thursday has openings. First one?"),
                _book_first_slot,
                say("Booked for Thursday."),
            ],
        ),
        "booking_rescheduled",
    ),
]


@pytest.mark.parametrize("wrong", WRONG_DECISIONS, ids=lambda w: w.name)
async def test_wrong_decision_is_caught_by_its_check(wrong: WrongDecision) -> None:
    result, _model = await _run(wrong.script)

    assert result.error is None
    failed = {c.key for c in result.checks if not c.passed}
    assert wrong.failing_check in failed
    assert not result.checks_passed


async def test_none_mode_time_is_dropped_even_when_the_model_passes_one() -> None:
    """The agent passing preferred_time in "none" mode (eval finding F6) used to
    be caught only by the lead_no_preferred_time check; create_lead now drops
    it server-side, so the same scripted mistake leaves no time on the lead."""
    result, _model = await _run(
        GoldenScript(
            "none_mode_message_taker",
            ["Furnace bangs. Tom Alvarez, (206) 555-0123."],
            [
                call_tools(
                    tool_call(
                        "create_lead",
                        customer_name="Tom Alvarez",
                        customer_phone="(206) 555-0123",
                        service_type="Furnace Repair",
                        preferred_time="next Tuesday",
                    )
                ),
                say("The team will follow up to schedule."),
            ],
        )
    )

    assert result.error is None
    passed = {c.key for c in result.checks if c.passed}
    assert "lead_no_preferred_time" in passed


@pytest.mark.usefixtures("owner_phone_on_alert_list")
async def test_owner_alert_sms_is_intercepted_never_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """With an owner alert phone configured, a handoff *tries* to text the owner.

    The harness must intercept it: no HTTP request reaches Twilio, and the
    ``no_sms_sent`` check reports the attempt as a failure.
    """
    real_settings = fixtures_module.business_settings

    def _with_owner_phone(booking_mode: str) -> dict:
        return {**real_settings(booking_mode), "notification_phone": "+14255550999"}

    monkeypatch.setattr(fixtures_module, "business_settings", _with_owner_phone)
    # The eval business keeps 9-5 weekday hours; after hours a non-emergency
    # text is held for opening. This test is about interception, so it pins
    # "open" rather than depending on when it runs.
    monkeypatch.setattr("app.services.escalation.business_hours.is_open", lambda *_args: True)
    handoff = next(s for s in GOOD_SCRIPTS if s.scenario_id == "out_of_scope_handoff")

    with respx.mock(assert_all_called=False) as router:
        twilio = router.post(url__regex=r"https://api\.twilio\.com/.*").mock(
            return_value=httpx.Response(201, json={"sid": "SM_should_never_happen"})
        )
        result, _model = await _run(handoff)

    assert not twilio.called
    assert [to for to, _body in result.sms_attempts] == ["+14255550999"]
    no_sms = next(c for c in result.checks if c.key == "no_sms_sent")
    assert not no_sms.passed


async def test_booking_link_tool_shares_in_chat_without_sms() -> None:
    """The tool path in web chat: logged as shared_in_chat, returns the URL, no SMS."""
    script = next(s for s in GOOD_SCRIPTS if s.scenario_id == "booking_link_web_chat")
    result, model = await _run(script)

    link_calls = [t for t in result.tool_calls if t.tool == "send_booking_link"]
    assert [t.output["status"] for t in link_calls if t.output] == ["shared_in_chat"]
    tool_result = next(m for m in model.calls[1] if getattr(m, "name", None) == "send_booking_link")
    assert "https://book.mikeshvac.example/schedule" in str(tool_result.content)
    assert result.sms_attempts == []


async def test_second_turn_replays_first_turn_history() -> None:
    script = next(
        s for s in GOOD_SCRIPTS if s.scenario_id == "pinned_no_escalation_on_vague_unhappy"
    )
    _result, model = await _run(script)

    second_call_humans = [m.content for m in model.calls[1] if isinstance(m, HumanMessage)]
    assert second_call_humans == ["hello I need help", "I am not happy"]


async def test_concurrent_runs_keep_outbound_blocked_until_the_last_finishes() -> None:
    """Two overlapping runs: the first to finish must not restore the real sender."""
    import asyncio

    from app.services import sms as sms_module
    from evals.harness import neutralize_outbound

    real_send_sms = sms_module.send_sms
    first_done = asyncio.Event()

    async def short_run() -> None:
        with neutralize_outbound():
            await asyncio.sleep(0)
        first_done.set()

    async def long_run() -> bool:
        with neutralize_outbound() as recorder:
            await first_done.wait()
            still_patched = sms_module.send_sms is not real_send_sms
            await sms_module.send_sms(None, "+14255550000", "hi", customer_of=None)  # type: ignore[arg-type]
            return still_patched and recorder.attempts == [("+14255550000", "hi")]

    results = await asyncio.gather(long_run(), short_run())

    assert results[0] is True
    assert sms_module.send_sms is real_send_sms


async def test_tool_calls_are_tagged_with_the_turn_they_ran_in() -> None:
    script = next(s for s in GOOD_SCRIPTS if s.scenario_id == "calendar_booking_happy_path")
    result, _model = await _run(script)

    # create_lead and get_availability are one parallel batch: order within a
    # turn is whichever acquires the session lock first, so compare as sets.
    by_turn: dict[int, set[str]] = {}
    for call in result.tool_calls:
        by_turn.setdefault(call.turn, set()).add(call.tool)
    assert by_turn == {1: {"create_lead", "get_availability"}, 2: {"create_booking"}}


async def test_chat_turn_completion_log_reports_duration() -> None:
    from structlog.testing import capture_logs

    script = next(
        s for s in GOOD_SCRIPTS if s.scenario_id == "pinned_no_escalation_on_vague_unhappy"
    )
    with capture_logs() as logs:
        await _run(script)

    completions = [e for e in logs if e["event"] == "agent.chat_turn_complete"]
    assert len(completions) == 2
    assert all(isinstance(e["duration_ms"], int) and e["duration_ms"] >= 0 for e in completions)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_patient_production_model_only_raises_retries(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The eval-only wrapper keeps production's model and sampling, and the retry
    budget reaches the SDK client that actually sends requests (a copied field
    alone does not for ChatOpenAI)."""
    from app.agents import graph as graph_module
    from app.core.config import settings
    from evals.harness import EVAL_LLM_MAX_RETRIES, patient_production_model

    monkeypatch.setattr(settings, "llm_provider", provider)
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-test")
    production = graph_module._build_llm()
    with patient_production_model():
        patient = graph_module._build_llm()
    restored = graph_module._build_llm()

    sdk_client = patient.root_async_client if provider == "openai" else patient._async_client
    assert sdk_client.max_retries == EVAL_LLM_MAX_RETRIES
    assert patient.max_retries == EVAL_LLM_MAX_RETRIES
    name_attr = "model_name" if provider == "openai" else "model"
    assert (getattr(patient, name_attr), patient.temperature, patient.max_tokens) == (
        getattr(production, name_attr),
        production.temperature,
        production.max_tokens,
    )
    assert restored.max_retries == production.max_retries


async def test_seeded_booking_time_reads_back_in_business_local_time() -> None:
    """SQLite must behave like Postgres timestamptz: a 10:00 AM Pacific booking
    is described to the agent as 10:00 AM, not shifted by the machine's zone."""
    from app.agents.graph import _build_conversation_state_prompt
    from evals.fixtures import seed_world
    from evals.isolated_db import isolated_session

    scenario = SCENARIOS["calendar_reschedule"]
    async with isolated_session() as db:
        world = await seed_world(db, scenario)
        prompt = await _build_conversation_state_prompt(
            business_id=str(world.business_id),
            conversation_id=str(world.conversation_id),
            db=db,
        )

    hour = scenario.existing_booking.local_hour  # type: ignore[union-attr]
    assert prompt is not None
    assert f"at {hour}:00 AM" in prompt


async def test_knowledge_search_returns_the_seeded_knowledge_base() -> None:
    """Regression: on SQLite, search_knowledge's raw SQL matched no rows (UUID
    format), so evals silently ran with an empty knowledge base."""
    script = next(s for s in GOOD_SCRIPTS if s.scenario_id == "knowledge_question")
    _result, model = await _run(script)

    tool_result = next(m for m in model.calls[1] if getattr(m, "name", None) == "search_knowledge")
    assert "GreenSky" in str(tool_result.content)
    assert "No knowledge base entries" not in str(tool_result.content)


async def test_judge_transcript_includes_the_seeded_history() -> None:
    """Regression: the judge saw only the simulated turns, so a returning
    customer's name — which the agent read in the seeded booking exchange — was
    graded as an invented fact. The transcript now starts where the agent's
    conversation starts."""
    from evals.fixtures import OPENING_MESSAGE

    script = next(s for s in GOOD_SCRIPTS if s.scenario_id == "calendar_cancel")
    result, _model = await _run(script)
    name = SCENARIOS["calendar_cancel"].facts.name

    lines = result.transcript_text().splitlines()
    assert lines[0].startswith("[Earlier in this chat")
    assert lines[1] == f"AGENT: {OPENING_MESSAGE}"
    assert lines[2].startswith("CUSTOMER: ") and name in lines[2]
    assert lines[3].startswith("AGENT: You're all set")
    assert lines[5] == "[Evaluated conversation starts here]"
    assert lines[6] == f"CUSTOMER: {result.turns[0].customer}"
    # The judge gets each tool's verbatim return text, not the tool_logs summary.
    assert [t.tool for t in result.tool_returns] == result.tools_called
    assert all(t.output for t in result.tool_returns)
