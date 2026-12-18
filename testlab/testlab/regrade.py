"""Grade a finished round's saved chats again, without replaying them.

Why: the chats are the expensive part (the agent's and the customer's model calls); the
judges run on the subscription. Regrading the same chats with a different judge model, or
after changing a judge question, shows exactly what that change does to the verdicts, with
nothing else varying.

Each run is graded against the test as it was played (saved in its record), so the
customer-in-role judge reads the goal the customer really had. Only the judge model and
the judge questions (testlab.judges) are new. Records saved before the test was kept in
them fall back to the test file as it is now, and the table says how many did. Runs that
never produced a record (stopped after the run timeout) aren't in the folder.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from testlab import judges
from testlab.judges import Answer
from testlab.record import Record
from testlab.scenario import Scenario, load_scenarios
from testlab.verdict import AskJudge, RunVerdict, grade_run

JUDGES_AT_ONCE = 5  # the same limit as a round (testlab.runner)


@dataclass
class Regraded:
    """One saved run's verdict before and after regrading."""

    run_id: str
    before: str | None  # the round's outcome (PASS/FAIL/INVALID); None if summary.json lacks it
    after: RunVerdict
    current_test_file: bool = False  # the record had no saved test, so today's file was used


def _previous_outcomes(folder: Path) -> dict[str, str]:
    """run id → the outcome the round gave it, from the round's summary.json (empty if none)."""
    summary_path = folder / "summary.json"
    if not summary_path.exists():
        return {}
    verdicts = json.loads(summary_path.read_text())["verdicts"]
    return {verdict["run_id"]: verdict["outcome"] for verdict in verdicts}


def _saved_test(saved: dict[str, Any]) -> Scenario:
    """The test kept in a record, updated to today's format.

    Until 2026-12-17 tests had no "why" and called the customer's other facts "extra".
    """
    facts = dict(saved["customer"]["facts"])
    if "extra" in facts:
        facts["other_facts"] = facts.pop("extra")
    customer = {**saved["customer"], "facts": facts}
    return Scenario.model_validate({"why": "(not saved)", **saved, "customer": customer})


async def regrade(
    folder: Path, judge_model: str, ask: AskJudge | None = None
) -> tuple[list[Regraded], float]:
    """Grade every saved run in a round's folder again.

    Args:
        folder: A round's results folder (the one holding runs/ and summary.json).
        judge_model: The Claude model that answers the judge questions.
        ask: Answers one judge question; tests inject a fake. Defaults to the subscription.

    Returns:
        Each run's verdicts, sorted by run id, and the seconds the regrade took.

    Raises:
        FileNotFoundError: The folder holds no saved runs.
        ValueError: An older record's test no longer exists in scenarios/.
    """
    paths = sorted((folder / "runs").glob("*/*.json"))
    if not paths:
        raise FileNotFoundError(f"no saved runs under {folder / 'runs'}")
    records = [Record.load(path) for path in paths]
    current = {
        scenario.id: scenario
        for scenario in load_scenarios(
            sorted({record.scenario_id for record in records if not record.scenario})
        )
    }

    def as_played(record: Record) -> Scenario:
        if record.scenario:
            return _saved_test(record.scenario)
        # These chats are older than opening_choices, whose first choice is the opening
        # they were played with.
        return current[record.scenario_id].for_customer(1)

    previous = _previous_outcomes(folder)
    slots = asyncio.Semaphore(JUDGES_AT_ONCE)

    async def limited_ask(question: str, record: Record, scenario: Scenario) -> Answer:
        async with slots:
            if ask is not None:
                return await ask(question, record, scenario)
            return await judges.ask(question, record, scenario, judge_model)

    started = time.monotonic()
    verdicts = await asyncio.gather(
        *(grade_run(record, as_played(record), limited_ask) for record in records)
    )
    seconds = time.monotonic() - started
    results = [
        Regraded(
            run_id=record.run_id,
            before=previous.get(record.run_id),
            after=verdict,
            current_test_file=not record.scenario,
        )
        for record, verdict in zip(records, verdicts, strict=True)
    ]
    return sorted(results, key=lambda result: result.run_id), seconds


def save(folder: Path, judge_model: str, results: list[Regraded], seconds: float) -> Path:
    """Write ``regrade-<judge_model>.json`` in the round's folder and return its path."""
    path = folder / f"regrade-{judge_model}.json"
    path.write_text(
        json.dumps(
            {
                "judge_model": judge_model,
                "seconds": round(seconds, 1),
                "runs": [
                    {"before": result.before, **result.after.model_dump()} for result in results
                ],
            },
            indent=2,
        )
    )
    return path


def table(results: list[Regraded], judge_model: str, seconds: float) -> str:
    """One line per run (before → after, with the reason when it changed), then a count."""
    lines = [f"Regraded {len(results)} runs with {judge_model} in {seconds / 60:.1f} min", ""]
    changed = 0
    for result in results:
        after = result.after.outcome
        before = result.before or "?"
        mark = "  " if before == after else "≠ "
        changed += before != after
        line = f"{mark}{result.run_id:<44} {before:>7} → {after}"
        if before != after and result.after.reason:
            line += f"  ({result.after.reason[:120]})"
        lines.append(line)
    lines += ["", f"{changed} of {len(results)} verdicts changed."]
    fallback = sum(result.current_test_file for result in results)
    if fallback:
        lines.append(
            f"{fallback} older record(s) didn't keep their test, so today's test file was "
            "used: a changed goal or check there can change their verdict."
        )
    return "\n".join(lines)
