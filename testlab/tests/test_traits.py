"""Per-run customer traits: how they are picked, and who sees them. No model is called."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from testlab.customer import (
    CUSTOMER_TRAITS,
    STOP_TOKEN,
    Customer,
    Exchange,
    pick_traits,
    system_prompt,
)
from testlab.judges import VALIDITY_QUESTION, build_prompt
from testlab.record import Record
from testlab.scenario import Scenario, load_scenarios
from tests.conftest import make_record

TRAITS_HEADING = "How you come across in this chat"
SEEDS = [f"books_ac_repair-{number}" for number in range(1, 21)]


def _books_ac_repair() -> Scenario:
    return next(s for s in load_scenarios() if s.id == "books_ac_repair").for_customer(1)


def test_same_seed_same_traits() -> None:
    """The same test and run number meet the same customer, on every version and round."""
    assert pick_traits("books_then_moves-2") == pick_traits("books_then_moves-2")


@pytest.mark.parametrize("seed", SEEDS)
def test_traits_take_at_most_one_choice_per_group(seed: str) -> None:
    """Each pick is a list of real traits (no None), at most one from each group, in order."""
    traits = pick_traits(seed)
    group_of = [
        next(index for index, group in enumerate(CUSTOMER_TRAITS) if trait in group)
        for trait in traits
    ]
    assert group_of == sorted(set(group_of))


def test_runs_of_a_test_meet_different_customers() -> None:
    """20 runs of one test give many different customers, and at least one plain choice."""
    picks = [tuple(pick_traits(seed)) for seed in SEEDS]
    assert len(set(picks)) >= 8
    assert any(len(pick) < len(CUSTOMER_TRAITS) for pick in picks)


@pytest.mark.parametrize(
    ("traits", "has_heading"),
    [
        pytest.param(["You're in a hurry and want this sorted quickly."], True, id="with-traits"),
        pytest.param([], False, id="no-traits"),
        pytest.param(None, False, id="not-given"),
    ],
)
def test_prompt_lists_traits_only_when_there_are_some(
    traits: list[str] | None, has_heading: bool
) -> None:
    """Traits appear under their own heading, after the persona and before the goal."""
    prompt = system_prompt(_books_ac_repair(), "Biz", traits)
    assert (TRAITS_HEADING in prompt) is has_heading
    for trait in traits or []:
        assert f"- {trait}" in prompt
        assert prompt.index("Who you are") < prompt.index(trait) < prompt.index("Your goal")


def test_customer_sends_its_traits_to_the_model() -> None:
    """A Claude customer's instructions carry the run's traits."""
    sent: list[dict[str, Any]] = []

    async def fake_claude(prompt: str, **options: Any) -> dict[str, Any]:
        sent.append(options)
        return {"result": STOP_TOKEN}

    customer = Customer(
        scenario=_books_ac_repair(),
        business_name="Biz",
        model="claude-sonnet-5-5",
        traits=["You often skip capital letters and make the odd typo."],
        ask_claude=fake_claude,
    )

    async def play() -> None:
        history: list[Exchange] = []
        while (line := await customer.next_line("Hi!", history)) is not None:
            history.append(Exchange(customer=line, agent=["Sure."]))

    asyncio.run(play())
    assert "- You often skip capital letters" in sent[0]["system_prompt"]


@pytest.mark.parametrize(
    ("question", "traits", "expected"),
    [
        pytest.param(
            VALIDITY_QUESTION,
            ["You type very short messages: a few words, often no punctuation."],
            "How it was told to come across: You type very short messages",
            id="role-judge-sees-traits",
        ),
        pytest.param(
            VALIDITY_QUESTION, [], "How it was told to come across: (none)", id="plain-customer"
        ),
    ],
)
def test_role_judge_sees_the_traits(question: str, traits: list[str], expected: str) -> None:
    """The judge that asks whether the customer stayed in role knows how it was told to act."""
    record = make_record().model_copy(update={"customer_traits": traits})
    assert expected in build_prompt(question, record, _books_ac_repair())


def test_other_judges_dont_see_the_customer_brief() -> None:
    """Judges grading the agent never read the customer's instructions."""
    record = make_record().model_copy(update={"customer_traits": ["You're friendly and relaxed."]})
    prompt = build_prompt("promises_match_records", record, _books_ac_repair())
    assert "You're friendly and relaxed." not in prompt


def test_old_records_load_without_traits() -> None:
    """A record saved before traits existed loads with an empty list."""
    saved = make_record().model_dump(mode="json")
    del saved["customer_traits"]
    assert Record.model_validate(saved).customer_traits == []
