"""Choosing the customer and judge models, and regrading saved chats. No model is called."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from testlab import claude_code, regrade
from testlab.cli import _parser
from testlab.customer import (
    STOP_TOKEN,
    Customer,
    Exchange,
    chat_as_text,
    uses_claude_code,
)
from testlab.judges import Answer
from testlab.record import Record
from testlab.scenario import Scenario, load_scenarios
from tests.conftest import booking, make_record


class _FakeClaude:
    """Stands in for claude_code.ask: replies from a list and keeps what it was sent."""

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, prompt: str, **options: Any) -> dict[str, Any]:
        self.calls.append({"prompt": prompt, **options})
        return {"result": self.replies.pop(0)}


def _books_ac_repair() -> Scenario:
    return next(s for s in load_scenarios() if s.id == "books_ac_repair").for_customer(1)


def _play(customer: Customer) -> list[str]:
    """Every line the customer sends, the agent answering each with "Sure."."""

    async def run() -> list[str]:
        history: list[Exchange] = []
        while (line := await customer.next_line("Hi!", history)) is not None:
            history.append(Exchange(customer=line, agent=["Sure."]))
        return [exchange.customer for exchange in history]

    return asyncio.run(run())


# ── Which route a customer model takes ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        pytest.param("claude-opus-5-5", True, id="claude-opus"),
        pytest.param("claude-sonnet-5-5", True, id="claude-sonnet"),
        pytest.param("gpt-4o-mini", False, id="openai-default"),
        pytest.param("gpt-claude-x", False, id="claude-not-at-start"),
    ],
)
def test_uses_claude_code(model: str, expected: bool) -> None:
    """Only model ids starting with "claude-" are played through Claude Code."""
    assert uses_claude_code(model) is expected


def test_chat_as_text_lists_the_chat_in_order() -> None:
    """The greeting, then each customer line and agent reply in order, then the instruction."""
    text = chat_as_text(
        "Hello, how can I help?",
        [Exchange("My AC is broken.", ["Sorry!", "What's your name?"]), Exchange("Dana.", [])],
    )
    lines = text.splitlines()
    assert lines[2:7] == [
        "ASSISTANT: Hello, how can I help?",
        "YOU: My AC is broken.",
        "ASSISTANT: Sorry!",
        "ASSISTANT: What's your name?",
        "YOU: Dana.",
    ]
    assert lines[-1] == "Write your next message as the customer."


# ── A Claude customer ─────────────────────────────────────────────────────────────────


def test_claude_customer_talks_until_the_stop_token_for_free() -> None:
    """A claude-... customer asks Claude Code with the persona as its system prompt; a
    "YOU:" label it adds is removed; it stops at the stop token; it adds no API cost."""
    fake = _FakeClaude(["YOU: My name is Dana.", STOP_TOKEN])
    customer = Customer(
        scenario=_books_ac_repair(),
        business_name="Biz",
        model="claude-opus-5-5",
        ask_claude=fake,
    )
    assert _play(customer)[1:] == ["My name is Dana."]
    assert customer.usd == 0.0
    first = fake.calls[0]
    assert first["model"] == "claude-opus-5-5"
    assert "Your goal:" in first["system_prompt"]
    assert "ASSISTANT: Hi!" in first["prompt"]


def test_claude_customer_failure_reaches_the_runner() -> None:
    """A Claude Code failure isn't swallowed: it reaches play(), which marks the run invalid."""

    async def failing(prompt: str, **options: Any) -> dict[str, Any]:
        raise claude_code.ClaudeCodeError("usage limit")

    customer = Customer(
        scenario=_books_ac_repair(),
        business_name="Biz",
        model="claude-opus-5-5",
        ask_claude=failing,
    )
    with pytest.raises(claude_code.ClaudeCodeError, match="usage limit"):
        _play(customer)


# ── claude -p output ──────────────────────────────────────────────────────────────────


def test_parse_output_returns_the_object() -> None:
    """A successful run's JSON comes back whole, reply text included."""
    output = claude_code.parse_output(json.dumps({"result": "Hi", "duration_ms": 900}), "", 0)
    assert output["result"] == "Hi"


@pytest.mark.parametrize(
    "stdout",
    [
        pytest.param("Usage limit reached", id="not-json"),
        pytest.param(json.dumps({"is_error": True, "result": "limit"}), id="error-flag"),
        pytest.param(json.dumps(["a list"]), id="not-an-object"),
    ],
)
def test_parse_output_refuses_failures(stdout: str) -> None:
    """Anything but a successful JSON object is a ClaudeCodeError."""
    with pytest.raises(claude_code.ClaudeCodeError):
        claude_code.parse_output(stdout, "", 1)


# ── Command line ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("argv", "customer", "judge"),
    [
        pytest.param(["run"], "claude-sonnet-5-5", "claude-opus-5-5", id="defaults"),
        pytest.param(
            ["run", "--customer-model", "claude-opus-5-5", "--judge-model", "claude-opus-5-5"],
            "claude-opus-5-5",
            "claude-opus-5-5",
            id="both-opus",
        ),
    ],
)
def test_run_model_options(argv: list[str], customer: str, judge: str) -> None:
    """`testlab run` takes the customer and judge models, defaulting to Sonnet (through
    Claude Code) and Opus."""
    arguments = _parser().parse_args(argv)
    assert (arguments.customer_model, arguments.judge_model) == (customer, judge)


# ── Regrading saved chats ─────────────────────────────────────────────────────────────


def _saved_round(folder: Path) -> None:
    """A round folder with two saved runs: one that passes its checks, one invalid."""
    good = make_record(bookings=[booking("2026-12-15T22:30:00+00:00")])
    good.run_id = "books_ac_repair-main-1"
    broken = make_record(invalid_reason="ReadTimeout")
    broken.run_id = "books_ac_repair-main-2"
    for record in (good, broken):
        record.save(folder / "runs" / "main")
    summary = {
        "verdicts": [
            {"run_id": "books_ac_repair-main-1", "outcome": "FAIL"},
            {"run_id": "books_ac_repair-main-2", "outcome": "INVALID"},
        ]
    }
    (folder / "summary.json").write_text(json.dumps(summary))


def test_regrade_compares_old_and_new_verdicts(tmp_path: Path) -> None:
    """Two saved runs, a judge that now says yes: the round's FAIL becomes a PASS (counted
    as a change), the invalid run stays invalid without asking anyone, and the results are
    saved next to the round."""
    _saved_round(tmp_path)
    asked: list[str] = []

    async def says_yes(question: str, record: Record, scenario: Scenario) -> Answer:
        asked.append(record.run_id)
        return Answer(question=question, answer="yes", quote="q", reason="r")

    results, seconds = asyncio.run(regrade.regrade(tmp_path, "claude-opus-5-5", says_yes))
    assert [(r.run_id, r.before, r.after.outcome) for r in results] == [
        ("books_ac_repair-main-1", "FAIL", "PASS"),
        ("books_ac_repair-main-2", "INVALID", "INVALID"),
    ]
    assert set(asked) == {"books_ac_repair-main-1"}
    text = regrade.table(results, "claude-opus-5-5", seconds)
    assert "1 of 2 verdicts changed." in text
    assert "2 older record(s) didn't keep their test" in text
    saved = json.loads(regrade.save(tmp_path, "claude-opus-5-5", results, seconds).read_text())
    assert saved["judge_model"] == "claude-opus-5-5"
    assert [run["outcome"] for run in saved["runs"]] == ["PASS", "INVALID"]


def test_regrade_judges_against_the_test_as_played(tmp_path: Path) -> None:
    """A record that kept its test is graded against that copy, not today's file: the judge
    sees the goal the customer really had, and the table reports no fallback."""
    played = _books_ac_repair()
    played = played.model_copy(
        update={"customer": played.customer.model_copy(update={"goal": "An older goal."})}
    )
    record = make_record(bookings=[booking("2026-12-15T22:30:00+00:00")])
    record.scenario = played.model_dump(mode="json")
    record.save(tmp_path / "runs" / "main")
    goals: list[str] = []

    async def says_yes(question: str, record: Record, scenario: Scenario) -> Answer:
        goals.append(scenario.customer.goal)
        return Answer(question=question, answer="yes", quote="q", reason="r")

    results, seconds = asyncio.run(regrade.regrade(tmp_path, "claude-opus-5-5", says_yes))
    assert set(goals) == {"An older goal."}
    assert not results[0].current_test_file
    assert "didn't keep their test" not in regrade.table(results, "claude-opus-5-5", seconds)


def test_regrade_reads_tests_saved_in_the_old_format(tmp_path: Path) -> None:
    """A chat saved before 2026-12-17, whose test has "extra" facts and no "why", can still
    be regraded, and the judge sees the customer's address."""
    record = make_record(bookings=[booking("2026-12-15T22:30:00+00:00")])
    saved = _books_ac_repair().model_dump(mode="json")
    del saved["why"]
    del saved["customer"]["opening_choices"]
    facts = saved["customer"]["facts"]
    facts["extra"] = facts.pop("other_facts")
    record.scenario = saved
    record.save(tmp_path / "runs" / "main")
    addresses: list[str] = []

    async def says_yes(question: str, record: Record, scenario: Scenario) -> Answer:
        addresses.append(scenario.customer.facts.other_facts["address"])
        return Answer(question=question, answer="yes", quote="q", reason="r")

    results, _ = asyncio.run(regrade.regrade(tmp_path, "claude-opus-5-5", says_yes))
    assert set(addresses) == {"1840 108th Ave NE, Bellevue, WA 98004"}
    assert results[0].after.outcome == "PASS"


def test_every_test_file_survives_being_saved_in_a_record() -> None:
    """Each test, saved as JSON the way a record keeps it, reads back unchanged."""
    for scenario in load_scenarios():
        assert Scenario.model_validate(scenario.model_dump(mode="json")) == scenario


def test_regrade_refuses_an_empty_folder(tmp_path: Path) -> None:
    """A folder with no saved runs is an error, not an empty report."""
    with pytest.raises(FileNotFoundError):
        asyncio.run(regrade.regrade(tmp_path, "claude-opus-5-5"))
