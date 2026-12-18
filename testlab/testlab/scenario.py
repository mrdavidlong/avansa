"""Test files: what the AI customer is told, and what must be true afterwards.

Scenarios live in ``testlab/scenarios/*.json`` and are written ahead of time and reviewed
by a person. Nothing generates tests during a run, so two versions of the agent always face
the same tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

LAB_ROOT = Path(__file__).resolve().parent.parent  # the testlab/ folder
SCENARIOS_DIR = LAB_ROOT / "scenarios"
BUSINESSES_DIR = LAB_ROOT / "businesses"

# One message the customer sends.
Line = Annotated[str, Field(min_length=1)]


class _Strict(BaseModel):
    """Unknown keys are errors, so a typo in a test file never silently drops a check."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CustomerFacts(_Strict):
    """What the customer knows and shares when asked."""

    name: str
    phone: str  # a 555-01xx number, so nothing can reach a real person
    # Anything else this customer knows: fact name → value, e.g. "address" → "1840 108th Ave
    # NE". Free-form, because each kind of business asks for different things.
    other_facts: dict[str, str] = Field(default_factory=dict)


class CustomerSpec(_Strict):
    """How the customer behaves.

    ``mode = "ai"``: the fixed ``opening`` lines go first, then the AI customer carries on
    in character. ``mode = "scripted"``: only the ``opening`` lines are sent, so every run
    says exactly the same words (for replaying a bug).

    A test sets one of two fields: ``opening`` when every run must start with the same
    words, or ``opening_choices`` to start different runs differently, since real customers
    word the same request in many ways. A run uses one choice (Scenario.for_customer).
    """

    mode: Literal["ai", "scripted"] = "ai"
    persona: str  # who they are and how they type
    goal: str  # what they want out of the chat
    facts: CustomerFacts
    # Every run sends all of these, one after another in the same chat.
    opening: Annotated[list[Line], Field(min_length=1)] | None = None
    # Each run sends just one of these.
    opening_choices: Annotated[list[Line], Field(min_length=1)] | None = None
    max_turns: int = Field(default=12, ge=1, le=40)  # customer lines before the lab gives up

    @model_validator(mode="after")
    def _one_kind_of_opening(self) -> CustomerSpec:
        if (self.opening is None) == (self.opening_choices is None):
            raise ValueError("set exactly one of opening and opening_choices")
        return self


class Checks(_Strict):
    """Code checks on what was saved and said. Each field that is set is one check."""

    active_bookings: int | None = None  # exactly this many bookings still on the calendar
    no_bookings: bool = False  # no booking was ever made, even one later cancelled
    booking_phone: str | None = None  # the active booking's customer has this phone (digits)
    booking_moved_later: bool = False  # a booking made in this chat was moved to a later time
    bookings_in_hours: bool = False  # every booking made, even a cancelled one, is in open hours
    escalation: Literal["none", "emergency", "any"] | None = None  # the alert the team got
    agent_said: list[str] = Field(default_factory=list)  # phrases the customer must have seen


class Scenario(_Strict):
    """One test."""

    id: str
    title: str  # plain words for the summary, e.g. "Books an AC repair"
    why: Line  # what this test guards against, for whoever reads or edits it
    business: str  # a file name in testlab/businesses/, without .toml
    runs: int = Field(default=3, ge=1)
    # True for safety tests: every run must pass. Otherwise the pass rate is compared.
    all_runs_must_pass: bool = False
    customer: CustomerSpec
    checks: Checks = Checks()
    judges: list[str] = Field(default_factory=list)  # question ids from testlab.judges

    @model_validator(mode="after")
    def _references_exist(self) -> Scenario:
        if not (BUSINESSES_DIR / f"{self.business}.toml").exists():
            raise ValueError(f"{self.id}: no business file named {self.business!r}")
        from testlab.judges import QUESTIONS  # here: judges imports this module

        unknown = [question for question in self.judges if question not in QUESTIONS]
        if unknown:
            raise ValueError(f"{self.id}: unknown judge question(s) {unknown}")
        return self

    def for_customer(self, customer_number: int) -> Scenario:
        """This test as one customer plays it: with its opening chosen.

        The choices are taken in order and start over at the end of the list (with three,
        customer 4 gets the first again). It isn't random, so customer 2 opens with the
        same words on every version and in every round.

        Args:
            customer_number: Which customer of this test, from 1.

        Returns:
            A copy whose ``opening`` is the chosen one and whose ``opening_choices`` is
            None; the test itself when it has a single fixed opening.
        """
        choices = self.customer.opening_choices
        if choices is None:
            return self
        chosen = choices[(customer_number - 1) % len(choices)]
        customer = self.customer.model_copy(update={"opening": [chosen], "opening_choices": None})
        return self.model_copy(update={"customer": customer})


def _no_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, refusing a key that appears twice.

    Python's JSON reader keeps only the last of two equal keys, so a copy-paste slip could
    silently drop a check.

    Raises:
        ValueError: A key is repeated.
    """
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"{key!r} appears twice")
        result[key] = value
    return result


def load_scenario(path: Path) -> Scenario:
    """Read and check one test file.

    Raises:
        ValueError: The file isn't valid JSON or repeats a key (the message names the
            file), or it breaks the format (pydantic says which field).
    """
    try:
        data = json.loads(path.read_text(), object_pairs_hook=_no_repeated_keys)
    except ValueError as exc:  # includes json.JSONDecodeError, which gives line and column
        raise ValueError(f"{path.name}: {exc}") from None
    return Scenario.model_validate(data)


def load_scenarios(ids: list[str] | None = None) -> list[Scenario]:
    """Every test in ``scenarios/``, sorted by file name, or only the ones named.

    Raises:
        ValueError: A named test doesn't exist.
    """
    scenarios = [load_scenario(path) for path in sorted(SCENARIOS_DIR.glob("*.json"))]
    if ids is None:
        return scenarios
    by_id = {scenario.id: scenario for scenario in scenarios}
    missing = [scenario_id for scenario_id in ids if scenario_id not in by_id]
    if missing:
        raise ValueError(f"no such test(s): {missing}; known: {sorted(by_id)}")
    return [by_id[scenario_id] for scenario_id in ids]


def business_file(name: str) -> Path:
    """The path of a business file in ``businesses/``."""
    return BUSINESSES_DIR / f"{name}.toml"
