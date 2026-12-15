"""The test customer: fixed opening lines, then (in "ai" mode) an AI playing the persona.

Two kinds of model can play it (``--customer-model``):

- **An OpenAI model** (the default, gpt-4o-mini), through the OpenAI API. It is a different
  company's model from the agent, so it doesn't share the agent's habits, and it runs at a
  non-zero temperature: real customers word things differently, and the pass *rate* over
  several runs measures how well the agent copes. It costs a fraction of a cent a run.
- **A Claude model** (any id starting with "claude-"), through Claude Code on the Claude
  subscription (testlab.claude_code). It costs no API money and follows multi-step goals
  better, but it shares a model family with the agent and has no temperature setting.

The prompt is adapted from api/evals/simulator.py, which taught us when it stops too late.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from testlab import claude_code
from testlab.costs import price
from testlab.scenario import Scenario
from testlab.settings import secret

CUSTOMER_MODEL = "gpt-4o-mini"  # the default; --customer-model picks another
CLAUDE_MODEL_PREFIX = "claude-"  # a model id starting with this runs through Claude Code
CUSTOMER_TEMPERATURE = 0.7
CUSTOMER_MAX_TOKENS = 200
CUSTOMER_MAX_RETRIES = 3  # the OpenAI account's rate limit is shared with production
# The library waits 10 minutes by default; one hung request once stalled a round for 26.
CUSTOMER_TIMEOUT_S = 60
STOP_TOKEN = "<<DONE>>"
# A Claude customer's reply usually takes 2 s; far longer means a usage limit or a hang.
CLAUDE_CUSTOMER_TIMEOUT_S = 120
# A Claude customer reads the chat as one text, so it is told to answer with its line only.
CLAUDE_REPLY_RULE = (
    "- Reply with only your next chat message: no label like 'YOU:', no quotes, no notes."
)
# Labels a Claude customer sometimes puts before its line anyway; they are removed.
_SPEAKER_LABEL = re.compile(r"^\s*(YOU|CUSTOMER)\s*:\s*", re.IGNORECASE)

# Asks a Claude model through Claude Code; injected so tests don't need the subscription.
AskClaude = Callable[..., Awaitable[dict[str, Any]]]


def uses_claude_code(model: str) -> bool:
    """Whether ``model`` plays the customer through Claude Code rather than the OpenAI API."""
    return model.startswith(CLAUDE_MODEL_PREFIX)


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


def chat_as_text(greeting: str, history: list[Exchange]) -> str:
    """The chat so far as one text, for a Claude customer, ending with what to do next."""
    lines = [
        "The chat so far (ASSISTANT is the business's chat assistant, YOU is you, the customer):",
        "",
        f"ASSISTANT: {greeting}",
    ]
    for exchange in history:
        lines.append(f"YOU: {exchange.customer}")
        lines.extend(f"ASSISTANT: {message}" for message in exchange.agent)
    lines += ["", "Write your next message as the customer."]
    return "\n".join(lines)


@dataclass
class Customer:
    """Plays one scenario's customer for one run."""

    scenario: Scenario
    business_name: str
    model: str = CUSTOMER_MODEL  # who plays the customer; see the module docstring
    client: AsyncOpenAI | None = None  # injected in tests; built from the key otherwise
    ask_claude: AskClaude = claude_code.ask  # injected in tests
    usd: float = 0.0  # what this customer's API calls cost so far (Claude Code calls are free)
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
        """Ask the AI for its next line; None when it sent the stop token or nothing.

        Raises:
            openai.OpenAIError: The OpenAI API failed (the run becomes invalid).
            testlab.claude_code.ClaudeCodeError: Claude Code failed (likewise).
        """
        if uses_claude_code(self.model):
            text = await self._ask_claude_code(greeting, history)
        else:
            text = await self._ask_openai(greeting, history)
        if not text or STOP_TOKEN in text:
            return None
        return text

    async def _ask_claude_code(self, greeting: str, history: list[Exchange]) -> str:
        """The next line from a Claude model, which reads the whole chat as one text."""
        output = await self.ask_claude(
            chat_as_text(greeting, history),
            model=self.model,
            system_prompt=system_prompt(self.scenario, self.business_name)
            + "\n"
            + CLAUDE_REPLY_RULE,
            timeout_s=CLAUDE_CUSTOMER_TIMEOUT_S,
        )
        return _SPEAKER_LABEL.sub("", str(output.get("result", ""))).strip()

    async def _ask_openai(self, greeting: str, history: list[Exchange]) -> str:
        """The next line from an OpenAI model. Roles are swapped: the agent is its "user"."""
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system_prompt(self.scenario, self.business_name)},
            {"role": "user", "content": greeting},
        ]
        for exchange in history:
            messages.append({"role": "assistant", "content": exchange.customer})
            messages.append({"role": "user", "content": "\n\n".join(exchange.agent)})
        response = await self._client().chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=CUSTOMER_TEMPERATURE,
            max_tokens=CUSTOMER_MAX_TOKENS,
        )
        if response.usage is not None:
            cached = getattr(response.usage.prompt_tokens_details, "cached_tokens", 0) or 0
            self.usd += price(
                self.model,
                response.usage.prompt_tokens,
                cached,
                response.usage.completion_tokens,
            )
        return (response.choices[0].message.content or "").strip()
