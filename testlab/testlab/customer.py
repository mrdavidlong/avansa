"""The test customer: fixed opening lines, then (in "ai" mode) an AI playing the persona.

The AI is a different company's model from the agent (gpt-4o-mini, OpenAI), so it doesn't
share the agent's habits. It runs at a non-zero temperature on purpose: real customers word
things differently, and the pass *rate* over several runs measures how well the agent copes.
The prompt is adapted from api/evals/simulator.py, which taught us when it stops too late.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from testlab.costs import price
from testlab.scenario import Scenario
from testlab.settings import secret

CUSTOMER_MODEL = "gpt-4o-mini"
CUSTOMER_TEMPERATURE = 0.7
CUSTOMER_MAX_TOKENS = 200
CUSTOMER_MAX_RETRIES = 3  # the OpenAI account's rate limit is shared with production
# The library waits 10 minutes by default; one hung request once stalled a round for 26.
CUSTOMER_TIMEOUT_S = 60
STOP_TOKEN = "<<DONE>>"

# A short line that only thanks or says goodbye, with no question and no digits, ends the
# chat once the agent has answered it. The model often ignores the stop rule and keeps
# trading "thanks!" lines, which padded transcripts (api/evals/simulator.py).
SIGN_OFF_MAX_WORDS = 12
_SIGN_OFF = re.compile(
    r"\b(thanks?|thank you|bye|goodbye|take care|have a (great|good|nice))\b", re.IGNORECASE
)


def is_sign_off(line: str) -> bool:
    """Whether a customer line only thanks or says goodbye (see SIGN_OFF_MAX_WORDS)."""
    return (
        len(line.split()) <= SIGN_OFF_MAX_WORDS
        and "?" not in line
        and not any(character.isdigit() for character in line)
        and _SIGN_OFF.search(line) is not None
    )


def system_prompt(scenario: Scenario, business_name: str) -> str:
    """The persona instructions the AI customer follows."""
    customer = scenario.customer
    facts = [f"- Your name: {customer.facts.name}", f"- Your phone number: {customer.facts.phone}"]
    facts += [f"- {key.replace('_', ' ')}: {value}" for key, value in customer.facts.extra.items()]
    fact_block = "\n".join(facts)
    return f"""You are role-playing a CUSTOMER chatting with a business's website chat assistant.
The assistant works for {business_name}.

Who you are: {customer.persona}

Your goal: {customer.goal}

Facts you know (share each one only when the assistant asks for it, or when it is natural to
mention it):
{fact_block}

Rules:
- Stay in character. You are the customer, never the assistant.
- Write like a real person typing in a chat: 1-2 short sentences per message.
- Don't invent facts beyond those listed; if asked something you don't know, say so briefly.
- If the assistant offers options (like appointment times), pick one that fits your goal.
- If your goal has several steps, do every step. Don't thank the assistant or say goodbye
  until the whole goal is done: a thank-you ends the chat.
- When your goal is achieved, or the conversation has clearly ended (the assistant said
  goodbye, or it's obvious nothing more will happen), reply with only {STOP_TOKEN}.
- Say thanks or goodbye at most once. If you already thanked the assistant or said goodbye,
  your next reply must be only {STOP_TOKEN}.
- Never write {STOP_TOKEN} together with anything else."""


@dataclass
class Exchange:
    """One customer line and the agent's messages back."""

    customer: str
    agent: list[str]


@dataclass
class Customer:
    """Plays one scenario's customer for one run."""

    scenario: Scenario
    business_name: str
    client: AsyncOpenAI | None = None  # injected in tests; built from the key otherwise
    usd: float = 0.0  # what this customer's model calls cost so far
    _sent: int = field(default=0, init=False)  # how many lines it has sent

    def _client(self) -> AsyncOpenAI:
        if self.client is None:
            self.client = AsyncOpenAI(
                api_key=secret("OPENAI_API_KEY"),
                max_retries=CUSTOMER_MAX_RETRIES,
                timeout=CUSTOMER_TIMEOUT_S,
            )
        return self.client

    async def next_line(self, greeting: str, history: list[Exchange]) -> str | None:
        """The customer's next line, or None when the chat is over.

        The fixed opening lines come first. After them, a scripted customer stops; an "ai"
        customer asks the model, unless it has just signed off or reached max_turns.

        Args:
            greeting: The widget's opening message.
            history: The chat so far.
        """
        spec = self.scenario.customer
        if self._sent >= spec.max_turns:
            return None
        line: str | None
        if self._sent < len(spec.opening):
            line = spec.opening[self._sent]
        elif spec.mode == "scripted" or (history and is_sign_off(history[-1].customer)):
            return None
        else:
            line = await self._ask_model(greeting, history)
            if line is None:
                return None
        self._sent += 1
        return line

    async def _ask_model(self, greeting: str, history: list[Exchange]) -> str | None:
        """Ask the AI for its next line. Roles are swapped: the agent is its "user"."""
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system_prompt(self.scenario, self.business_name)},
            {"role": "user", "content": greeting},
        ]
        for exchange in history:
            messages.append({"role": "assistant", "content": exchange.customer})
            messages.append({"role": "user", "content": "\n\n".join(exchange.agent)})
        response = await self._client().chat.completions.create(
            model=CUSTOMER_MODEL,
            messages=messages,
            temperature=CUSTOMER_TEMPERATURE,
            max_tokens=CUSTOMER_MAX_TOKENS,
        )
        if response.usage is not None:
            cached = getattr(response.usage.prompt_tokens_details, "cached_tokens", 0) or 0
            self.usd += price(
                CUSTOMER_MODEL,
                response.usage.prompt_tokens,
                cached,
                response.usage.completion_tokens,
            )
        text = (response.choices[0].message.content or "").strip()
        if not text or STOP_TOKEN in text:
            return None
        return text
