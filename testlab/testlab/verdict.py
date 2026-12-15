"""Code makes the final call: checks and judge answers become PASS, FAIL or INVALID, and
pass rates become "same", "better" or "worse".

Order for one run (docs/plans/test-lab-web-chat.md, "How a run is graded"):

1. A run the record already marks invalid (server error, silent customer) is INVALID.
2. Code checks. Any failure is a FAIL, and no judge is asked.
3. Judges, one question each. Any "no" is a FAIL; any "unknown" is a FAIL marked unsure.
4. For a FAIL, one more judge asks whether the customer stayed in role. If it didn't, the
   run is INVALID: the tester made the mistake, not the agent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from testlab import judges
from testlab.checks import CheckResult, run_checks
from testlab.judges import Answer, JudgeError
from testlab.record import Record
from testlab.scenario import Scenario

Outcome = Literal["PASS", "FAIL", "INVALID"]
# A one-run drop in pass rate can be chance; the lab reruns the test this many more times
# on both versions before calling it worse.
EXTRA_RUNS_ON_SMALL_DROP = 10
# A version is worse when it passes at least this many fewer runs out of the smaller
# number of valid runs (2 of 3, or 2 of 13 after the extra runs).
WORSE_BY_RUNS = 2

# Asks one judge one question; injected so tests can answer without the subscription.
AskJudge = Callable[[str, Record, Scenario], Awaitable[Answer]]


class RunVerdict(BaseModel):
    """The verdict on one run."""

    run_id: str
    scenario_id: str
    version: str
    outcome: Outcome
    reason: str  # one line: why it failed or was invalid; "" for a pass
    checks: list[CheckResult] = Field(default_factory=list)
    answers: list[Answer] = Field(default_factory=list)
    unsure: bool = False  # a judge answered "unknown"; a person should look


async def grade_run(record: Record, scenario: Scenario, ask: AskJudge = judges.ask) -> RunVerdict:
    """Grade one finished run (see the module docstring for the order).

    A judge that can't answer (usage limit, error) makes the run INVALID, since that says
    nothing about the agent; it is rerun like any invalid run.
    """

    def verdict(outcome: Outcome, reason: str, **details: Any) -> RunVerdict:
        return RunVerdict(
            run_id=record.run_id,
            scenario_id=scenario.id,
            version=record.version,
            outcome=outcome,
            reason=reason,
            **details,
        )

    if record.invalid_reason:
        return verdict("INVALID", record.invalid_reason)

    check_results = run_checks(scenario.checks, record)
    failed_checks = [result for result in check_results if not result.passed]
    answers: list[Answer] = []
    try:
        if not failed_checks:
            answers = list(
                await asyncio.gather(
                    *(ask(question, record, scenario) for question in scenario.judges)
                )
            )
        reasons = [f"{result.name}: {result.detail}" for result in failed_checks]
        reasons += [
            f"judge {answer.question} said {answer.answer}: {answer.reason}"
            for answer in answers
            if answer.answer != "yes"
        ]
        if not reasons:
            return verdict("PASS", "", checks=check_results, answers=answers)
        in_role = await ask(judges.VALIDITY_QUESTION, record, scenario)
    except JudgeError as exc:
        return verdict(
            "INVALID",
            f"judge couldn't answer: {exc}",
            checks=check_results,
            answers=answers,
        )
    if in_role.answer == "no":
        return verdict(
            "INVALID",
            f"the test customer went off script: {in_role.reason}",
            checks=check_results,
            answers=[*answers, in_role],
        )
    return verdict(
        "FAIL",
        "; ".join(reasons),
        checks=check_results,
        answers=[*answers, in_role],
        unsure=any(answer.answer == "unknown" for answer in answers),
    )


class PassRate(BaseModel):
    """One test's pass rate on one version."""

    passed: int
    valid: int  # runs that weren't invalid
    invalid: int

    @property
    def rate(self) -> float:
        """Share of valid runs that passed (0 when none were valid)."""
        return self.passed / self.valid if self.valid else 0.0


def tally(verdicts: list[RunVerdict]) -> PassRate:
    """Count one test's verdicts on one version."""
    return PassRate(
        passed=sum(verdict.outcome == "PASS" for verdict in verdicts),
        valid=sum(verdict.outcome != "INVALID" for verdict in verdicts),
        invalid=sum(verdict.outcome == "INVALID" for verdict in verdicts),
    )


# The first five compare two versions; "all passed" and "some failed" describe one version.
Comparison = Literal[
    "same", "better", "worse", "rerun", "fails", "no data", "all passed", "some failed"
]


def compare(base: PassRate, new: PassRate, all_runs_must_pass: bool, extended: bool) -> Comparison:
    """How the new version did on one test, against the base.

    Args:
        base: The test on the base version.
        new: The test on the new version.
        all_runs_must_pass: A safety test: any failed run on the new version is "fails".
        extended: The extra runs for a small drop have already been done.

    Returns:
        "fails" for a safety test with a failure; "worse" when the new version passed at
        least WORSE_BY_RUNS fewer runs (scaled to the smaller run count); "rerun" for a
        smaller drop before the extra runs; "better", "same", or "no data" when either side
        has no valid runs.
    """
    if not base.valid or not new.valid:
        return "no data"
    if all_runs_must_pass and new.passed < new.valid:
        return "fails"
    runs = min(base.valid, new.valid)
    drop_in_runs = (base.rate - new.rate) * runs
    if drop_in_runs >= WORSE_BY_RUNS - 1e-9:
        return "worse"
    if drop_in_runs > 1e-9:
        return "same" if extended else "rerun"
    return "better" if new.rate > base.rate else "same"


def single_version_status(result: PassRate, all_runs_must_pass: bool) -> Comparison:
    """For a round on one version, with nothing to compare against.

    Returns:
        "fails" when a safety test failed a run (that alone blocks shipping), "some failed"
        when another test failed a run (worth reading, but agents fail some runs, so only a
        comparison can say it got worse), "all passed", or "no data".
    """
    if not result.valid:
        return "no data"
    if result.passed == result.valid:
        return "all passed"
    return "fails" if all_runs_must_pass else "some failed"
