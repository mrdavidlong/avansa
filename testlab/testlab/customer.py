"""The test customer: fixed opening lines, then (in "ai" mode) an AI playing the persona.

Two kinds of model can play it (``--customer-model``):

- **A Claude model** (any id starting with "claude-"; the default, Claude Sonnet 5.5),
  through Claude Code on the Claude subscription (testlab.claude_code). It costs no API
  money. Sonnet is the default since 2026-12-15: in 10 runs each of the reschedule test it
  followed the goal every time and its traits showed plainly (terse, chatty, lowercase,
  skeptical), while gpt-4o-mini echoed the goal's wording in nearly every run and once
  drifted off it, and Haiku spoke as the assistant or leaked its instructions in 3 runs
  (docs/plans/test-lab-web-chat.md).
- **An OpenAI model** (e.g. gpt-4o-mini), through the OpenAI API, at a non-zero
  temperature. It is a different company's model from the agent and costs a fraction of a
  cent a run.

Each run's customer also gets a few traits (CUSTOMER_TRAITS): how long its messages are,
whether it makes typos, its mood, whether it volunteers details. Temperature can't give that
variety: Claude models take no temperature setting, and on gpt-4o-mini a higher one changes
wording, not behavior, while making the customer drift off its goal. The traits are picked
from the test and the customer number, so customer 2 of a test is the same on every
version and in every round, and the record saves them.

The prompt is adapted from api/evals/simulator.py, which taught us when it stops too late.
"""

from __future__ import annotations

import random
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

CUSTOMER_MODEL = "claude-sonnet-5-5"  # the default; --customer-model picks another
CLAUDE_MODEL_PREFIX = "claude-"  # a model id starting with this runs through Claude Code
CUSTOMER_TEMPERATURE = 0.7  # OpenAI customers only; Claude models take no temperature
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


# How the AI customer writes, in four groups: message length, typos, mood, and volunteering
# details or asking back. Every run makes exactly four picks, one from each group, each entry
# in a group equally likely. A pick of None means "normal in this way" and is dropped, so a
# customer ends up with 0 to 4 traits (see pick_traits for a real example).
#
# Why None is here: without it every customer would always carry four habits at once. The
# typo group, with no None, would leave only "typos", so every customer would make typos.
# Most real customers write normally, so None keeps many of them plain.
#
# The count of None sets the odds: the typo group has two None and one trait, so typos come up
# in 1 run in 3 (10,000 runs measured 33.3%). Add a None to make a trait rarer, remove one to
# make it more common. Where None sits in a group doesn't change the odds, but reordering a
# group does change which run gets which trait, so rounds before and after a reorder met
# different customers.
#
# Traits change how the customer writes, never its goal or facts.
CUSTOMER_TRAITS: tuple[tuple[str | None, ...], ...] = (
    (
        None,
        "You type very short messages: a few words, often no punctuation.",
        "You're chatty: you add a little detail or small talk to each message.",
    ),
    (None, None, "You often skip capital letters and make the odd typo."),
    (
        None,
        "You're in a hurry and want this sorted quickly.",
        "You're a little skeptical: you want to be sure things are right before agreeing.",
        "You're friendly and relaxed.",
    ),
    (
        None,
        "You sometimes mention a detail before you're asked for it.",
        "You sometimes answer a question with a quick question of your own first.",
    ),
)


def pick_traits(seed: str) -> list[str]:
    """Pick this run's traits: one entry from each of the four CUSTOMER_TRAITS groups.

    Always makes four picks, then drops the None ones, so the list has 0 to 4 traits. The
    same seed always gives the same list, on any machine.

    Args:
        seed: Any text; the lab uses "<test id>-<customer number>", so customer 2 of a
            test is the same on every version and in every round.

    Returns:
        The chosen traits in group order, leaving out the plain (None) choices; can be empty.

    Example (real output) for ``pick_traits("books_ac_repair-2")``, group by group:

    - message length: "You type very short messages: a few words, often no punctuation."
    - typos: None, so dropped
    - mood: "You're a little skeptical: you want to be sure things are right before agreeing."
    - details: "You sometimes answer a question with a quick question of your own first."

    It returns those three strings as a list, and that run's customer has all three at once.
    """
    chooser = random.Random(seed)  # a string seed gives the same picks on every machine
    return [trait for group in CUSTOMER_TRAITS if (trait := chooser.choice(group)) is not None]


def uses_claude_code(model: str) -> bool:
    """Whether ``model`` plays the customer through Claude Code rather than the OpenAI API."""
    return model.startswith(CLAUDE_MODEL_PREFIX)


# A short line that thanks or says goodbye, with no question and no digits, counts as a
# sign-off. Two sign-offs in a row end the chat: the model often ignores the stop rule and
# keeps trading "thanks!" lines, which padded transcripts (api/evals/simulator.py). One is
# not enough, because a polite line that still moves the chat on looks the same: "Ray
# Okafor. Thanks for checking on it." once ended a chat before anything was booked
# (2026-12-15), and the agent was failed for it.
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


def signed_off(history: list[Exchange]) -> bool:
    """Whether the customer's last two lines were both sign-offs (see is_sign_off)."""
    return len(history) >= 2 and all(is_sign_off(e.customer) for e in history[-2:])


def system_prompt(scenario: Scenario, business_name: str, traits: list[str] | None = None) -> str:
    """The persona instructions the AI customer follows.

    Args:
        traits: This run's traits (pick_traits); none adds nothing to the persona.
    """
    customer = scenario.customer
    style = ""
    if traits:
        style = (
            "\n\nHow you come across in this chat (where it clashes with the persona above, "
            "the persona wins; it never changes your goal or facts):\n"
            + "\n".join(f"- {trait}" for trait in traits)
        )
    facts = [f"- Your name: {customer.facts.name}", f"- Your phone number: {customer.facts.phone}"]
    facts += [
        f"- {key.replace('_', ' ')}: {value}" for key, value in customer.facts.other_facts.items()
    ]
    fact_block = "\n".join(facts)
    return f"""You are role-playing a CUSTOMER chatting with a business's website chat assistant.
The assistant works for {business_name}.

Who you are: {customer.persona}{style}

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

    scenario: Scenario  # with its opening already chosen (Scenario.for_customer)
    business_name: str
    model: str = CUSTOMER_MODEL  # who plays the customer; see the module docstring
    traits: list[str] = field(default_factory=list)  # this run's traits (pick_traits)
    client: AsyncOpenAI | None = None  # injected in tests; built from the key otherwise
    ask_claude: AskClaude = claude_code.ask  # injected in tests
    usd: float = 0.0  # what this customer's API calls cost so far (Claude Code calls are free)
    _sent: int = field(default=0, init=False)  # how many lines it has sent

    def __post_init__(self) -> None:
        """Refuse a test whose opening wasn't chosen.

        Raises:
            ValueError: Without this, the AI would make up its own first line and the run
                would quietly test something else.
        """
        if self.scenario.customer.opening is None:
            raise ValueError(f"{self.scenario.id}: choose an opening first (for_customer)")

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
        customer asks the model, unless it has signed off twice running or reached max_turns.

        Args:
            greeting: The widget's opening message.
            history: The chat so far.
        """
        spec = self.scenario.customer
        if self._sent >= spec.max_turns:
            return None
        opening = spec.opening or []  # never empty here: __post_init__ checked it
        line: str | None
        if self._sent < len(opening):
            line = opening[self._sent]
        elif spec.mode == "scripted" or signed_off(history):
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
            system_prompt=system_prompt(self.scenario, self.business_name, self.traits)
            + "\n"
            + CLAUDE_REPLY_RULE,
            timeout_s=CLAUDE_CUSTOMER_TIMEOUT_S,
        )
        return _SPEAKER_LABEL.sub("", str(output.get("result", ""))).strip()

    async def _ask_openai(self, greeting: str, history: list[Exchange]) -> str:
        """The next line from an OpenAI model. Roles are swapped: the agent is its "user"."""
        messages: list[ChatCompletionMessageParam] = [
            {
                "role": "system",
                "content": system_prompt(self.scenario, self.business_name, self.traits),
            },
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
