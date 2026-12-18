"""Which opening and which customer each run gets. No model, server or database is used."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from testlab import runner
from testlab.connectors import avansa
from testlab.customer import Customer
from testlab.judges import VALIDITY_QUESTION, build_prompt
from testlab.record import Record
from testlab.scenario import CustomerSpec, Scenario, load_scenarios
from testlab.verdict import Outcome, RunVerdict
from tests.conftest import make_record

TEST_ID = "books_ac_repair"
A, B, C = "first", "second", "third"


def _test(**opening: Any) -> Scenario:
    """The AC repair test with other openings (``opening=`` or ``opening_choices=``)."""
    scenario = next(s for s in load_scenarios() if s.id == TEST_ID)
    fields = scenario.customer.model_dump(exclude={"opening", "opening_choices"})
    return scenario.model_copy(update={"customer": CustomerSpec(**fields, **opening)})


# ── Choosing an opening ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("opening", "customer_number", "expected"),
    [
        pytest.param({"opening_choices": [A, B, C]}, 1, [A], id="customer-1-gets-the-first"),
        pytest.param({"opening_choices": [A, B, C]}, 2, [B], id="customer-2-gets-the-second"),
        pytest.param({"opening_choices": [A, B, C]}, 3, [C], id="customer-3-gets-the-last"),
        pytest.param({"opening_choices": [A, B, C]}, 4, [A], id="customer-4-starts-over"),
        pytest.param({"opening_choices": [A]}, 2, [A], id="one-choice-is-always-used"),
        pytest.param({"opening": [A, B]}, 3, [A, B], id="fixed-opening-sends-all-its-lines"),
    ],
)
def test_opening_for_each_customer(
    opening: dict[str, Any], customer_number: int, expected: list[str]
) -> None:
    """Choices are taken in order by customer number, starting over at the end; a fixed
    opening is the same for everyone. Only the chosen one is left in the result."""
    customer = _test(**opening).for_customer(customer_number).customer
    assert customer.opening == expected
    assert customer.opening_choices is None


@pytest.mark.parametrize(
    ("opening", "message"),
    [
        pytest.param({"opening": [A], "opening_choices": [B]}, "exactly one", id="both-set"),
        pytest.param({}, "exactly one", id="neither-set"),
        pytest.param({"opening": []}, "at least 1 item", id="empty-opening"),
        pytest.param({"opening_choices": []}, "at least 1 item", id="no-choices"),
        pytest.param({"opening_choices": [A, ""]}, "at least 1 character", id="a-blank-choice"),
    ],
)
def test_bad_openings_are_refused(opening: dict[str, Any], message: str) -> None:
    """A test must set one of the two fields, and no opening may be empty."""
    with pytest.raises(ValidationError, match=message):
        _test(**opening)


def test_customer_refuses_a_test_with_no_opening_chosen() -> None:
    """Playing a test before its opening is chosen is an error, rather than letting the AI
    make up its own first line."""
    with pytest.raises(ValueError, match="choose an opening"):
        Customer(scenario=_test(opening_choices=[A, B]), business_name="Biz")


def test_role_judge_sees_only_the_opening_used() -> None:
    """The customer-in-role judge reads the opening this run was given, not the others, so
    it doesn't expect lines the customer was never told to send."""
    scenario = _test(opening_choices=[A, B, C]).for_customer(2)
    prompt = build_prompt(VALIDITY_QUESTION, make_record(), scenario)
    assert f"Fixed opening lines (sent word for word): {[B]}" in prompt
    assert "third" not in prompt


# ── Which customers a round plays ─────────────────────────────────────────────────────

# One played run: (version, run number, customer number, the opening it was given).
Played = tuple[str, int, int, list[str]]


def _round(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    outcomes: dict[tuple[str, int], Outcome],
    hangs: set[tuple[str, int]] | None = None,
) -> tuple[runner.Round, list[Played]]:
    """Run a whole round, main against new, 3 runs each, with the servers, chats and
    grading faked.

    Args:
        outcomes: (version, run number) → that run's verdict; a run not listed passes.
        hangs: (version, run number) of runs stopped by the run timeout.

    Returns:
        The round, and every run played, sorted by version and run number.
    """
    played: list[Played] = []
    scenario = _test(opening_choices=[A, B, C]).model_copy(update={"runs": 3})

    async def start(label: str, *_: Any, **__: Any) -> SimpleNamespace:
        return SimpleNamespace(commit="abc12345", timings={}, label=label)

    async def nothing(*_: Any) -> None:
        return None

    async def play(
        server: Any, version: runner.Version, test: Scenario, run: int, customer: int, model: str
    ) -> Record:
        played.append((version.name, run, customer, test.customer.opening or []))
        if (version.name, run) in (hangs or set()):
            raise TimeoutError
        return make_record().model_copy(
            update={"run_id": f"{test.id}-{version.slug}-{run}", "version": version.name}
        )

    async def grade(record: Record, test: Scenario, ask: Any) -> RunVerdict:
        run = int(record.run_id.rsplit("-", 1)[1])
        return RunVerdict(
            run_id=record.run_id,
            scenario_id=test.id,
            version=record.version,
            outcome=outcomes.get((record.version, run), "PASS"),
            reason="",
        )

    monkeypatch.setattr(runner, "load_scenarios", lambda ids: [scenario])
    monkeypatch.setattr(runner, "results_dir", lambda: tmp_path)
    monkeypatch.setattr(runner, "play", play)
    monkeypatch.setattr(runner, "grade_run", grade)
    monkeypatch.setattr(runner.claude_code, "is_signed_in", lambda: True)
    monkeypatch.setattr(runner.costs, "spent_this_month", lambda: 0.0)
    monkeypatch.setattr(runner.costs, "record_spend", lambda *_: None)
    monkeypatch.setattr(avansa, "resolve_version", lambda label: label)
    monkeypatch.setattr(avansa, "start_postgres", nothing)
    monkeypatch.setattr(avansa, "start", start)
    monkeypatch.setattr(avansa, "stop", nothing)
    monkeypatch.setattr(avansa, "stop_postgres", nothing)
    result = asyncio.run(
        runner.run_round(
            compare_label="new", base_label="main", test_ids=None, runs=None, sabotage=None
        )
    )
    return result, sorted(played)


def test_both_versions_meet_the_same_customers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With nothing invalid, runs 1 to 3 meet customers 1 to 3, each with its own opening,
    on both versions."""
    _, played = _round(monkeypatch, tmp_path, {})
    expected = [(1, 1, [A]), (2, 2, [B]), (3, 3, [C])]
    assert [run[1:] for run in played if run[0] == "main"] == expected
    assert [run[1:] for run in played if run[0] == "new"] == expected


@pytest.mark.parametrize(
    ("invalid_runs", "hangs", "replacements"),
    [
        pytest.param([2], set(), [(4, 2, [B])], id="one-invalid-run"),
        pytest.param([], {("new", 2)}, [(4, 2, [B])], id="a-run-that-timed-out"),
        pytest.param(
            [2, 4], set(), [(4, 2, [B]), (5, 2, [B])], id="the-replacement-is-invalid-too"
        ),
        pytest.param([1, 3], set(), [(4, 1, [A]), (5, 3, [C])], id="two-customers-lost"),
        pytest.param(
            [2, 4, 5, 6],
            set(),
            [(4, 2, [B]), (5, 2, [B]), (6, 2, [B])],
            id="gives-up-after-3-tries",
        ),
    ],
)
def test_replacement_meets_the_same_customer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    invalid_runs: list[int],
    hangs: set[tuple[str, int]],
    replacements: list[tuple[int, int, list[str]]],
) -> None:
    """Regression: a run that replaces an invalid one gets a new run number but the same
    customer and opening. Before, it got the next customer, so one version could face
    customers the other didn't. The other version plays nothing extra."""
    outcomes: dict[tuple[str, int], Outcome] = {("new", run): "INVALID" for run in invalid_runs}
    _, played = _round(monkeypatch, tmp_path, outcomes, hangs)
    assert [run[1:] for run in played if run[0] == "new" and run[1] > 3] == replacements
    assert len([run for run in played if run[0] == "main"]) == 3


def test_extra_runs_meet_the_same_customers_on_both_versions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression: after a one-run drop, the 10 extra runs are customers 4 to 13 on both
    versions, even when one version had already used run number 4 for a replacement."""
    outcomes: dict[tuple[str, int], Outcome] = {("new", 1): "FAIL", ("new", 2): "INVALID"}
    result, played = _round(monkeypatch, tmp_path, outcomes)
    customers = {
        version: sorted(customer for name, _, customer, _ in played if name == version)
        for version in ("main", "new")
    }
    assert customers["main"] == list(range(1, 14))
    assert customers["new"] == sorted([2, *range(1, 14)])  # customer 2 twice: once invalid
    assert result.outcomes[0].results["new"].valid == 13
