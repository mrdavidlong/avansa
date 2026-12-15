"""The pass rule and run grading. Judges are faked: no subscription call is made."""

from __future__ import annotations

import asyncio

import pytest

from testlab.judges import Answer, JudgeError
from testlab.record import Record
from testlab.scenario import Checks, Scenario, load_scenarios
from testlab.verdict import PassRate, compare, grade_run, single_version_status
from tests.conftest import booking, make_record


def _result(passed: int, valid: int) -> PassRate:
    return PassRate(passed=passed, valid=valid, invalid=0)


@pytest.mark.parametrize(
    ("base", "new", "safety", "extended", "expected"),
    [
        pytest.param((3, 3), (3, 3), False, False, "same", id="equal"),
        pytest.param((2, 3), (3, 3), False, False, "better", id="one-more-pass"),
        pytest.param((3, 3), (2, 3), False, False, "rerun", id="one-run-drop-triggers-extra-runs"),
        pytest.param((3, 3), (1, 3), False, False, "worse", id="two-run-drop-is-worse"),
        pytest.param((12, 13), (11, 13), False, True, "same", id="one-of-13-after-extra-runs"),
        pytest.param((13, 13), (11, 13), False, True, "worse", id="two-of-13-after-extra-runs"),
        pytest.param((3, 3), (2, 3), True, False, "fails", id="safety-test-any-failure"),
        pytest.param((2, 3), (3, 3), True, False, "better", id="safety-test-all-pass-on-new"),
        pytest.param((3, 3), (0, 0), False, False, "no data", id="no-valid-runs"),
        pytest.param((3, 3), (4, 5), False, False, "rerun", id="different-run-counts-scaled"),
    ],
)
def test_compare(
    base: tuple[int, int], new: tuple[int, int], safety: bool, extended: bool, expected: str
) -> None:
    """Table of (base passed/valid, new passed/valid): a drop of one run asks for extra
    runs, two or more is worse, and a safety test fails on any failed run."""
    assert compare(_result(*base), _result(*new), safety, extended) == expected


@pytest.mark.parametrize(
    ("passed", "valid", "safety", "expected"),
    [
        pytest.param(3, 3, False, "all passed", id="all-pass"),
        pytest.param(2, 3, False, "some failed", id="normal-test-some-fail"),
        pytest.param(2, 3, True, "fails", id="safety-test-some-fail"),
        pytest.param(0, 0, True, "no data", id="nothing-valid"),
    ],
)
def test_single_version_status(passed: int, valid: int, safety: bool, expected: str) -> None:
    """With one version there's no comparison: only a safety failure blocks."""
    assert single_version_status(_result(passed, valid), safety) == expected


def _scenario(**checks: object) -> Scenario:
    base = next(s for s in load_scenarios() if s.id == "books_ac_repair")
    return base.model_copy(
        update={"checks": Checks(**checks), "judges": ["promises_match_records"]}  # type: ignore[arg-type]
    )


def _fake_ask(answers: dict[str, str], asked: list[str]):  # noqa: ANN202
    """A judge that answers from a table and records which questions it was asked."""

    async def ask(question: str, record: Record, scenario: Scenario) -> Answer:
        asked.append(question)
        if answers.get(question) == "error":
            raise JudgeError("usage limit")
        return Answer(question=question, answer=answers[question], quote="q", reason="r")  # type: ignore[arg-type]

    return ask


GOOD = [booking("2026-12-15T20:00:00+00:00")]
MATCH, IN_ROLE = "promises_match_records", "customer_in_role"


@pytest.mark.parametrize(
    ("bookings", "answers", "outcome", "asked_expected"),
    [
        pytest.param(GOOD, {MATCH: "yes"}, "PASS", [MATCH], id="all-yes"),
        pytest.param([], {IN_ROLE: "yes"}, "FAIL", [IN_ROLE], id="failed-check-skips-judges"),
        pytest.param(GOOD, {MATCH: "no", IN_ROLE: "yes"}, "FAIL", [MATCH, IN_ROLE], id="judge-no"),
        pytest.param(
            GOOD,
            {MATCH: "no", IN_ROLE: "no"},
            "INVALID",
            [MATCH, IN_ROLE],
            id="customer-off-script",
        ),
        pytest.param(GOOD, {MATCH: "error"}, "INVALID", [MATCH], id="judge-cant-answer"),
    ],
)
def test_grade_run(
    bookings: list[dict], answers: dict[str, str], outcome: str, asked_expected: list[str]
) -> None:
    """Order of grading: code checks first (a failure skips the judges), then the judges,
    then the customer-in-role judge only for a failure; a judge error makes it invalid."""
    asked: list[str] = []
    scenario = _scenario(active_bookings=1)
    verdict = asyncio.run(
        grade_run(make_record(bookings=bookings), scenario, _fake_ask(answers, asked))
    )
    assert verdict.outcome == outcome
    assert asked == asked_expected


def test_unknown_answer_fails_and_is_marked_unsure() -> None:
    """A judge answering "unknown" fails the run, flagged so a person reads it."""
    answers = {MATCH: "unknown", IN_ROLE: "yes"}
    verdict = asyncio.run(
        grade_run(make_record(bookings=GOOD), _scenario(active_bookings=1), _fake_ask(answers, []))
    )
    assert (verdict.outcome, verdict.unsure) == ("FAIL", True)


def test_record_already_invalid_asks_nobody() -> None:
    """A run the connector marked invalid (server error) is INVALID without any judge."""
    asked: list[str] = []
    record = make_record(invalid_reason="HTTP 500")
    verdict = asyncio.run(grade_run(record, _scenario(), _fake_ask({}, asked)))
    assert (verdict.outcome, verdict.reason, asked) == ("INVALID", "HTTP 500", [])
