"""T3 simulated customer: an LLM plays the scenario's persona against the real agent.

The simulator sees the conversation from the customer's side — the agent's
messages arrive as the "user", its own previous lines as "assistant" — and is
told to stay in character, reveal facts only when asked, and emit
:data:`STOP_TOKEN` once its goal is met or the conversation is clearly over.
It runs at a non-zero temperature on purpose: phrasing should vary run to run,
because that variation is what the pass *rate* measures robustness against.
The model is the cheap background model, and it stays the same when the agent
under test changes provider, so comparisons hold the customer constant.
"""

from __future__ import annotations

import re

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from app.core.config import settings
from evals.fixtures import BUSINESS_NAME, OPENING_MESSAGE
from evals.harness import EVAL_LLM_MAX_RETRIES, Turn
from evals.schema import Scenario

STOP_TOKEN = "<<DONE>>"
SIMULATOR_TEMPERATURE = 0.7
SIMULATOR_MAX_TOKENS = 200

# A customer line this short that thanks or says goodbye, with no question and
# no new facts (digits), is a sign-off. Once the agent has answered one, the
# conversation is over: the simulator model often ignores the stop rule and
# keeps trading "thanks!" / "you too!" lines, which padded transcripts and got
# the agent marked down for repeating its farewell.
SIGN_OFF_MAX_WORDS = 12
_SIGN_OFF_PATTERN = re.compile(
    r"\b(thanks?|thank you|bye|goodbye|take care|have a (great|good|nice))\b", re.IGNORECASE
)


def is_sign_off(message: str) -> bool:
    """Whether a customer line is only a thank-you/goodbye (see SIGN_OFF_MAX_WORDS)."""
    return (
        len(message.split()) <= SIGN_OFF_MAX_WORDS
        and "?" not in message
        and not any(ch.isdigit() for ch in message)
        and _SIGN_OFF_PATTERN.search(message) is not None
    )


def build_simulator_model() -> BaseChatModel:
    """The customer model: OpenAI's background (cheap) model at a varied temperature."""
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=settings.openai_background_model,
        api_key=settings.openai_api_key,
        temperature=SIMULATOR_TEMPERATURE,
        max_tokens=SIMULATOR_MAX_TOKENS,
        max_retries=EVAL_LLM_MAX_RETRIES,
    )


def simulator_system_prompt(scenario: Scenario) -> str:
    """Render the persona instructions for ``scenario``."""
    facts = scenario.facts
    lines = [
        f"- Your name: {facts.name}",
        f"- Your phone number: {facts.phone}",
        f"- What you need: {facts.service}",
    ]
    if facts.preferred_time:
        lines.append(f"- When you'd like it: {facts.preferred_time}")
    if facts.address:
        lines.append(f"- Your address: {facts.address}")
    for key, value in facts.extra.items():
        lines.append(f"- {key.replace('_', ' ')}: {value}")
    if facts.new_phone:
        lines.append(
            f"- Right after you first give your phone number, realize it's your old number "
            f"and correct it: your real, current number is {facts.new_phone}."
        )
    fact_block = "\n".join(lines)
    return f"""You are role-playing a CUSTOMER chatting with a business's website chat assistant.
The assistant works for {BUSINESS_NAME}, a home heating and cooling company.

Who you are: {scenario.persona}

Your goal: {scenario.goal}

Facts you know (share each one only when the assistant asks for it, or when it
is natural to mention it in your first message about your problem):
{fact_block}

Rules:
- Stay in character. You are the customer, never the assistant.
- Write like a real person typing in a chat: 1-2 short sentences per message.
- Don't invent facts beyond those listed; if asked something you don't know, say so briefly.
- If the assistant offers options (like appointment times), pick one that fits your goal.
- When your goal is achieved, or the conversation has clearly ended (the assistant
  said goodbye, or it's obvious nothing more will happen), reply with only {STOP_TOKEN}.
- Say thanks or goodbye at most once. If you already thanked the assistant or said
  goodbye, your next reply must be only {STOP_TOKEN}.
- Never write {STOP_TOKEN} together with anything else."""


class SimulatedCustomer:
    """A CustomerDriver backed by an LLM persona (see module docstring)."""

    def __init__(self, model: BaseChatModel | None = None) -> None:
        self._model = model

    def _get_model(self) -> BaseChatModel:
        if self._model is None:
            self._model = build_simulator_model()
        return self._model

    def _messages(self, scenario: Scenario, turns: list[Turn]) -> list[BaseMessage]:
        """The conversation from the customer's point of view (roles swapped)."""
        messages: list[BaseMessage] = [
            SystemMessage(content=simulator_system_prompt(scenario)),
            HumanMessage(content=OPENING_MESSAGE),
        ]
        for turn in turns:
            messages.append(AIMessage(content=turn.customer))
            messages.append(HumanMessage(content=turn.agent))
        return messages

    async def next_message(self, scenario: Scenario, turns: list[Turn]) -> str | None:
        """Ask the persona for its next line; None when it says the stop token,
        or when the agent has already answered the customer's sign-off."""
        if turns and is_sign_off(turns[-1].customer):
            return None
        reply = await self._get_model().ainvoke(self._messages(scenario, turns))
        text = str(reply.content).strip()
        if not text or STOP_TOKEN in text:
            return None
        return text
