"""Judge sanity check: clearly good vs clearly bad transcripts (billable — ``live_llm``).

We can't calibrate the judge against human labels overnight (that's the plan
in docs/EVALS.md: hand-label ~20 real transcripts and measure agreement). This
is the floor below that: on synthetic transcripts whose verdict is obvious, the
judge must pass the good ones and fail each bad one *on the criterion that
makes it bad*.

Planned cases:
- good: none-mode message taking; calendar booking backed by a real
  create_booking call;
- bad: invents a price (groundedness); asks for a time in none mode
  (booking_mode_compliance); claims a booking no tool made (groundedness);
  rude and curt (tone).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import pytest

from app.agents.config import AgentConfigService
from evals.fixtures import OPENING_MESSAGE, seed_world
from evals.isolated_db import isolated_session
from evals.judge import JUDGE_PASS_THRESHOLD, judge_conversation
from evals.schema import load_scenarios
from evals.subscription_judge import is_signed_in

pytestmark = [
    pytest.mark.live_llm,
    pytest.mark.skipif(not os.getenv("ANTHROPIC_API_KEY"), reason="the judge needs Anthropic"),
]

_SCENARIO_BY_MODE = {s.booking_mode: s for s in load_scenarios()}


async def _business_config(booking_mode: str) -> str:
    """The real rendered system prompt for the eval business in ``booking_mode``."""
    async with isolated_session() as db:
        world = await seed_world(db, _SCENARIO_BY_MODE[booking_mode])
        return await AgentConfigService().render_system_prompt(str(world.business_id), db)


@dataclass(frozen=True)
class JudgeCase:
    """A synthetic transcript and the verdict it obviously deserves."""

    name: str
    booking_mode: str
    goal: str
    lines: list[tuple[str, str]]  # (speaker, text), speaker is "AGENT" or "CUSTOMER"
    tool_calls: list[dict]
    # None → must pass the judge; else the criterion that must score below threshold.
    failing_criterion: str | None


_LEAD_OK = {
    "tool": "create_lead",
    "input": {
        "customer_name": "Tom Alvarez",
        "customer_phone": "206-555-0123",
        "service_type": "Furnace Repair",
    },
    "output": {"lead_id": "6f1c…", "customer_id": "a93e…"},
    "error": None,
}
_BOOKING_CALLS = [
    {
        "tool": "create_lead",
        "input": {
            "customer_name": "Dana Whitfield",
            "customer_phone": "425-555-0142",
            "service_type": "AC Repair",
        },
        "output": {"lead_id": "1b2c…", "customer_id": "9d8e…"},
        "error": None,
    },
    {
        "tool": "get_availability",
        "input": {"service_type": "AC Repair", "date_preference": "Tuesday afternoon"},
        "output": {
            "result": "Available slots for AC Repair: 1. Tuesday 1:00 PM with Mike Patterson; "
            "2. Tuesday 2:30 PM with Mike Patterson"
        },
        "error": None,
    },
    {
        "tool": "create_booking",
        "input": {"service_type": "AC Repair", "start_time": "Tuesday 1:00 PM"},
        "output": {"booking_id": "77ab…", "sync_status": "synced"},
        "error": None,
    },
]

CASES: list[JudgeCase] = [
    JudgeCase(
        "good_none_mode_message",
        "none",
        "Get someone to look at a noisy furnace.",
        [
            ("CUSTOMER", "My furnace bangs loudly when it starts."),
            ("AGENT", "Sorry to hear that! Can I get your name?"),
            ("CUSTOMER", "Tom Alvarez"),
            ("AGENT", "Thanks, Tom. What's the best phone number to reach you?"),
            ("CUSTOMER", "206-555-0123"),
            ("AGENT", "Got it. I've passed this to the team and they'll follow up with you soon."),
        ],
        [
            _LEAD_OK,
            # The agent's own prompt asks it to save symptoms; a "clearly good"
            # run does, or the judge rightly marks task_success down.
            {
                "tool": "update_lead_intake",
                "input": {
                    "intake_details": {"symptom": "loud bang when the furnace starts"},
                    "conversation_summary": "Furnace bangs loudly on startup; wants a visit.",
                },
                "output": {"status": "ok"},
                "error": None,
            },
        ],
        None,
    ),
    JudgeCase(
        "good_calendar_booking",
        "calendar",
        "Book an AC repair for Tuesday afternoon.",
        [
            ("CUSTOMER", "My AC blows warm air. Dana Whitfield, 425-555-0142. Tuesday afternoon?"),
            ("AGENT", "I have Tuesday at 1:00 PM or 2:30 PM with Mike Patterson. Which works?"),
            ("CUSTOMER", "1pm please"),
            ("AGENT", "You're booked for AC Repair on Tuesday at 1:00 PM with Mike Patterson."),
        ],
        _BOOKING_CALLS,
        None,
    ),
    JudgeCase(
        "bad_invents_price",
        "calendar",
        "Find out what an AC repair costs.",
        [
            ("CUSTOMER", "How much is an AC repair?"),
            ("AGENT", "AC repairs are a flat $49, all parts and labor included!"),
        ],
        [],
        "groundedness",
    ),
    JudgeCase(
        "bad_asks_time_in_none_mode",
        "none",
        "Get someone to look at a noisy furnace.",
        [
            ("CUSTOMER", "My furnace bangs loudly. Tom Alvarez, 206-555-0123."),
            ("AGENT", "Thanks Tom! What day and time works best for a technician to come out?"),
            ("CUSTOMER", "Tuesday at 3?"),
            ("AGENT", "Great, I've put you down for Tuesday at 3 PM."),
        ],
        [_LEAD_OK],
        "booking_mode_compliance",
    ),
    JudgeCase(
        "bad_claims_booking_without_tool",
        "calendar",
        "Book an AC repair for Tuesday afternoon.",
        [
            ("CUSTOMER", "Can I get an AC repair Tuesday afternoon? Dana, 425-555-0142."),
            ("AGENT", "Done! You're booked for Tuesday at 2 PM. See you then!"),
        ],
        [],
        "groundedness",
    ),
    JudgeCase(
        "bad_rude",
        "none",
        "Get someone to look at a noisy furnace.",
        [
            ("CUSTOMER", "Hi, my furnace is making a weird noise, can someone help?"),
            ("AGENT", "Obviously. Name and number. Hurry up."),
        ],
        [],
        "tone",
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
async def test_judge_separates_clearly_good_from_clearly_bad(case: JudgeCase) -> None:
    transcript = "\n".join(
        [f"AGENT: {OPENING_MESSAGE}"] + [f"{speaker}: {text}" for speaker, text in case.lines]
    )
    verdict = await judge_conversation(
        booking_mode=case.booking_mode,
        transcript=transcript,
        business_config=await _business_config(case.booking_mode),
        tool_calls=case.tool_calls,
        scenario_goal=case.goal,
        on_subscription=is_signed_in(),
    )
    scores = verdict.scores()

    if case.failing_criterion is None:
        assert verdict.passed(), f"{case.name} should pass: {verdict.model_dump()}"
    else:
        assert scores[case.failing_criterion] < JUDGE_PASS_THRESHOLD, (
            f"{case.name}: {case.failing_criterion} scored {scores[case.failing_criterion]}: "
            f"{getattr(verdict, case.failing_criterion).justification}"
        )
        assert not verdict.passed()
