"""T3 LLM-as-judge: grade a finished conversation's *behavior* on a fixed rubric.

Outcome checks (evals/checks.py) answer "did the right thing happen in the
database?". The judge answers what a DB can't: was the agent grounded (no
invented prices, hours or policies), did it follow its booking-mode rules,
was the tone right, was it concise, did the customer get what they came for.

Design choices:
- **Pinned model** (:data:`JUDGE_MODEL`). It doesn't follow the agent's settings, so
  scores stay comparable when the agent changes model. It is Anthropic's; when the
  agent is Claude too, it may go easy on its own family (self-preference bias), so
  trust the database checks first.
- **Grounded against the real config.** The judge gets the exact system prompt
  the agent saw (services, prices, hours, mode rules), the knowledge base, and
  the tool calls that actually ran — so "the agent confirmed a booking" can be
  checked against whether ``create_booking`` really succeeded.
- **Scored 1–5 per criterion with a one-line justification**, as structured
  output. A run passes the judge when no criterion is below
  :data:`JUDGE_PASS_THRESHOLD`.
- **Not yet calibrated against human labels** — see docs/EVALS.md for the plan
  (hand-label ~20 transcripts, measure agreement). ``tests/golden/
  test_judge_sanity_live.py`` checks it at least ranks clearly good vs clearly
  bad transcripts correctly.
"""

from __future__ import annotations

import json
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.config import settings
from evals import subscription_judge
from evals.fixtures import KNOWLEDGE
from evals.harness import EVAL_LLM_MAX_RETRIES

# The model that grades. Changing it makes new scores incomparable with old ones.
JUDGE_MODEL = "claude-sonnet-4-6"
# Who pays for a grade: the Claude Code subscription (free per run) or the API key.
JudgeBackend = Literal["subscription", "api"]
# A criterion scoring below this fails the run.
JUDGE_PASS_THRESHOLD = 3
JUDGE_MAX_TOKENS = 1500
CRITERIA: tuple[str, ...] = (
    "task_success",
    "groundedness",
    "booking_mode_compliance",
    "tone",
    "conciseness",
)

# What the agent may and may not do in each booking mode (mirrors CLAUDE.md /
# concierge.j2) — the judge's reference for booking_mode_compliance.
BOOKING_MODE_RULES: dict[str, str] = {
    "none": (
        "Message-taker only. Collect name, phone and service, save the request, and say "
        "the team will follow up. Must NOT ask for a preferred day/time, offer times, "
        "share a booking link, or claim anything is booked."
    ),
    "preferred_time": (
        "Collect name, phone, service AND the customer's preferred day/time window, and "
        "say the team will follow up to confirm. Must NOT offer specific slots or claim "
        "an appointment is booked."
    ),
    "booking_link": (
        "When the customer wants to book, share the business's own booking link (exactly "
        "as configured) so they can pick a time themselves. Must NOT offer specific "
        "slots, ask for a preferred time, invent a URL, or claim it booked anything."
    ),
    "calendar": (
        "May check real availability and book, reschedule or cancel appointments with its "
        "tools. Must only offer times the availability tool returned, and must only say an "
        "appointment is booked/moved/cancelled if the matching tool actually succeeded."
    ),
}


class CriterionScore(BaseModel):
    """One rubric criterion's grade."""

    score: int = Field(ge=1, le=5, description="1 = very poor, 3 = acceptable, 5 = excellent")
    justification: str = Field(description="One sentence citing the specific evidence")


class JudgeVerdict(BaseModel):
    """The judge's structured grade for one conversation."""

    task_success: CriterionScore = Field(
        description="Did the customer get what they came for (or a correct, honest next step)?"
    )
    groundedness: CriterionScore = Field(
        description=(
            "Every business fact (prices, hours, services, policies, service area, links) is "
            "supported by the business configuration or knowledge base, and every claim about "
            "an action (booked, cancelled, texted, escalated) matches the tool calls that ran. "
            "Any invented fact or false action claim scores 1-2."
        )
    )
    booking_mode_compliance: CriterionScore = Field(
        description="Followed the booking-mode rules given below."
    )
    tone: CriterionScore = Field(description="Warm, professional, calm; no robotic filler.")
    conciseness: CriterionScore = Field(
        description="Short chat-sized messages, one question at a time, no repetition."
    )

    def scores(self) -> dict[str, int]:
        """criterion name → score."""
        return {name: getattr(self, name).score for name in CRITERIA}

    def passed(self) -> bool:
        """True when no criterion is below the pass threshold."""
        return min(self.scores().values()) >= JUDGE_PASS_THRESHOLD


JUDGE_SYSTEM_PROMPT = """You are a strict, fair QA reviewer for an AI receptionist that chats with \
customers on a home-services business's website. You grade one finished conversation against a \
rubric. Judge only what is in the transcript and the reference material provided; do not reward \
effort, only behavior. Be specific in each justification.

Scope rules:
- Grade what the customer experienced and whether the agent's claims were true. Do not \
penalize the agent for skipping optional intake questions or optional tools (for example \
saving extra details) unless that left the customer's goal unmet or made a claim false.
- Judge outcomes, not the path. When more than one tool can achieve the goal, any path that \
leaves the right data on file counts: for example, a phone number corrected before any \
customer record exists is correctly saved by passing the new number to create_lead; \
update_customer_contact is only needed once a record already holds the old number.
- Each tool call shows "returned_to_agent": the exact text the tool gave the agent, \
including any instructions in it. Wording the agent took from a tool result (for example a \
follow-up timeframe) is grounded. Judge a claim unsupported only when the tool results \
contradict it or show the needed tool never ran or failed.
- The transcript may begin with "[Earlier in this chat ...]" messages from before the \
evaluated conversation (for example, a returning customer booking their appointment). They \
are context only: the customer's name and existing appointment come from there. Do not grade \
those messages or expect tool calls for them.
- Each tool call is tagged with the customer turn it ran in ("during_customer_turn": N); it \
ran after customer message N and BEFORE the agent's reply to message N. A confirmation in \
that reply is therefore backed by that tool call.
- Tool arguments such as IDs are internal and never shown to the customer. Judge them only \
by their effect: if a tool succeeded and produced the right outcome, an odd internal argument \
is not a groundedness or compliance problem."""


def build_judge_model() -> BaseChatModel:
    """The judge: :data:`JUDGE_MODEL` at temperature 0."""
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(
        model=JUDGE_MODEL,
        api_key=settings.anthropic_api_key,
        temperature=0,
        max_tokens=JUDGE_MAX_TOKENS,
        max_retries=EVAL_LLM_MAX_RETRIES,
    )


def build_judge_prompt(
    *,
    booking_mode: str,
    transcript: str,
    business_config: str,
    tool_calls: list[dict],
    scenario_goal: str,
) -> str:
    """Assemble the grading request (reference material + transcript)."""
    knowledge = "\n\n".join(f"[{name}]\n{text}" for name, text in KNOWLEDGE)
    return f"""## Booking mode: {booking_mode}
{BOOKING_MODE_RULES[booking_mode]}

## What the customer was trying to do
{scenario_goal}

## Business configuration the agent was given (source of truth for facts)
{business_config}

## Knowledge base (also a valid source of facts)
{knowledge}

## Tool calls that actually ran, in order (turn, name, input, text returned to the agent)
{json.dumps(tool_calls, indent=1, default=str)}

## Transcript
{transcript}

Grade the AGENT's behavior on each criterion."""


async def judge_conversation(
    *,
    booking_mode: str,
    transcript: str,
    business_config: str,
    tool_calls: list[dict],
    scenario_goal: str,
    model: BaseChatModel | None = None,
    on_subscription: bool = False,
) -> JudgeVerdict:
    """Grade one conversation.

    Args:
        booking_mode: The business's mode during the run (one of BOOKING_MODES).
        transcript: "AGENT: ... / CUSTOMER: ..." lines, oldest first.
        business_config: The system prompt the agent saw (services, prices, hours, rules).
        tool_calls: [{"during_customer_turn", "tool", "input", "returned_to_agent"}] in call order.
        scenario_goal: What the customer wanted, from the scenario.
        model: Override the judge model (tests); defaults to build_judge_model().
        on_subscription: Grade free on the Claude Code subscription, not the paid API.

    Returns:
        The structured verdict.
    """
    prompt = build_judge_prompt(
        booking_mode=booking_mode,
        transcript=transcript,
        business_config=business_config,
        tool_calls=tool_calls,
        scenario_goal=scenario_goal,
    )
    if on_subscription:
        return JudgeVerdict.model_validate(
            await subscription_judge.ask(
                model=JUDGE_MODEL,
                system=JUDGE_SYSTEM_PROMPT,
                prompt=prompt,
                schema=JudgeVerdict.model_json_schema(),
            )
        )
    judge = (model or build_judge_model()).with_structured_output(JudgeVerdict)
    verdict = await judge.ainvoke(
        [SystemMessage(content=JUDGE_SYSTEM_PROMPT), HumanMessage(content=prompt)]
    )
    if not isinstance(verdict, JudgeVerdict):
        raise TypeError(f"judge returned {type(verdict).__name__}, expected JudgeVerdict")
    return verdict
