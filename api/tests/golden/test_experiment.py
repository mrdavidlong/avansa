"""Offline tests for the experiment core and the LangSmith runner (no network).

Planned cases:
- percentile: empty, single value, nearest-rank p50/p95;
- per-run feedback: pass flag, one key per check and judge criterion, latency, cost;
- summarize: pass rate and gate per scenario (at/below threshold, zero runs),
  check-failure counts, judge means, skipped (budget) runs count as failures;
- report: table row per scenario and a transcript for each failed run;
- spend meter: stops at the cap, never stops without one;
- dataset sync: creates, updates changed, deletes removed, idempotent re-run;
- prompt hash: stable and short.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

from evals.cost import UsageTotals
from evals.experiment import (
    BudgetExceededError,
    SpendMeter,
    outcome_feedback,
    percentile,
    render_report,
    skipped_outcome,
    summarize,
    summary_feedback,
)
from evals.run_langsmith import PROMPT_HASH_CHARS, prompt_hash, sync_dataset
from evals.schema import load_scenarios

SCENARIOS = {s.id: s for s in load_scenarios()}


def _outcome(
    scenario_id: str,
    passed: bool,
    *,
    failed_check: str | None = None,
    task_success: int = 5,
    latencies: tuple[int, ...] = (1000, 2000),
) -> dict[str, Any]:
    checks = [{"key": "no_sms_sent", "passed": True, "detail": "0 SMS attempt(s)"}]
    if failed_check:
        checks.append({"key": failed_check, "passed": False, "detail": "0 call(s)"})
    return {
        "scenario_id": scenario_id,
        "booking_mode": SCENARIOS[scenario_id].booking_mode,
        "passed": passed,
        "checks": checks,
        "judge": {
            "task_success": {"score": task_success, "justification": "…"},
            "tone": {"score": 4, "justification": "…"},
        },
        "judge_passed": task_success >= 3,
        "judge_error": None,
        "turns": [{"customer": "hi", "agent": "hello", "latency_ms": ms} for ms in latencies],
        "tools_called": ["create_lead"],
        "sms_attempts": 0,
        "error": None,
        "usage": {},
        "cost_usd": 0.01,
    }


@pytest.mark.parametrize(
    ("values", "pct", "expected"),
    [
        ([], 50, None),
        ([7.0], 95, 7.0),
        ([1, 2, 3, 4], 50, 2),
        ([float(v) for v in range(1, 21)], 95, 19.0),
        ([5, 1, 3], 100, 5),
    ],
)
def test_percentile(values: list[float], pct: float, expected: float | None) -> None:
    assert percentile(values, pct) == expected


def test_outcome_feedback_has_one_key_per_signal() -> None:
    feedback = {
        f["key"]: f["score"]
        for f in outcome_feedback(
            _outcome("calendar_cancel", False, failed_check="tool_called:cancel_booking")
        )
    }

    assert feedback["passed"] == 0
    assert feedback["check.no_sms_sent"] == 1
    assert feedback["check.tool_called:cancel_booking"] == 0
    assert feedback["judge.task_success"] == 5
    assert feedback["turn_latency_max_ms"] == 2000
    assert feedback["turns"] == 2
    assert feedback["cost_usd"] == 0.01


def test_summarize_rates_gate_and_failures() -> None:
    scenarios = [
        SCENARIOS["calendar_cancel"],
        SCENARIOS["knowledge_question"],
        SCENARIOS["calendar_reschedule"],
    ]
    outcomes = [
        # 2/3 → meets the default 2/3 threshold
        _outcome("calendar_cancel", True),
        _outcome("calendar_cancel", True),
        _outcome("calendar_cancel", False, failed_check="booking_cancelled", task_success=2),
        # 1/3 → below threshold
        _outcome("knowledge_question", True),
        _outcome("knowledge_question", False, failed_check="tool_called:search_knowledge"),
        skipped_outcome(SCENARIOS["knowledge_question"], "budget"),
        # calendar_reschedule: zero runs → gate fails
    ]

    summary = summarize(outcomes, scenarios)
    by_id = {s.scenario_id: s for s in summary.scenarios}

    assert by_id["calendar_cancel"].gate_ok
    assert by_id["calendar_cancel"].check_failures == {"booking_cancelled": 1}
    assert by_id["calendar_cancel"].judge_means["task_success"] == pytest.approx(4.0)
    assert not by_id["knowledge_question"].gate_ok
    assert by_id["knowledge_question"].passes == 1
    assert not by_id["calendar_reschedule"].gate_ok
    assert not summary.gate_ok
    assert summary.overall_pass_rate == pytest.approx(3 / 6)
    assert len(summary.turn_latencies_ms) == 10  # skipped run has no turns


def test_summary_feedback_reports_rate_latency_and_cost() -> None:
    outcomes = [_outcome("calendar_cancel", True), _outcome("calendar_cancel", False)]
    feedback = {f["key"]: f["score"] for f in summary_feedback(outcomes)}

    assert feedback["pass_rate"] == 0.5
    assert feedback["turn_latency_p50_ms"] == 1000
    assert feedback["turn_latency_p95_ms"] == 2000
    assert feedback["total_cost_usd"] == 0.02


def test_report_lists_every_scenario_and_failed_transcripts() -> None:
    scenarios = [SCENARIOS["calendar_cancel"], SCENARIOS["knowledge_question"]]
    outcomes = [
        _outcome("calendar_cancel", True),
        _outcome("knowledge_question", False, failed_check="tool_called:search_knowledge"),
    ]
    report = render_report("demo", summarize(outcomes, scenarios), {"LangSmith experiment": "x"})

    assert "| calendar_cancel | calendar | 1/1 | ✅" in report
    assert "| knowledge_question | calendar | 0/1 | ❌" in report
    assert "## Failed runs" in report
    assert "check `tool_called:search_knowledge` failed" in report
    assert "CUSTOMER: hi" in report


def test_spend_meter() -> None:
    capped = SpendMeter(budget_usd=1.0)
    capped.ensure_budget()
    capped.usage.add("gpt-4o", 400_000, 0)  # $1.00
    with pytest.raises(BudgetExceededError):
        capped.ensure_budget()

    uncapped = SpendMeter(budget_usd=None)
    uncapped.usage.merge(capped.usage)
    uncapped.ensure_budget()


@dataclass
class _Example:
    id: uuid.UUID
    inputs: dict[str, Any]
    outputs: dict[str, Any]
    metadata: dict[str, Any]


@dataclass
class _FakeLangSmith:
    """In-memory stand-in for the four dataset calls sync_dataset makes."""

    examples: dict[uuid.UUID, _Example] = field(default_factory=dict)
    datasets: set[str] = field(default_factory=set)
    # (operation, scenario_id or example id) in call order
    calls: list[tuple[str, str]] = field(default_factory=list)

    def has_dataset(self, *, dataset_name: str) -> bool:
        return dataset_name in self.datasets

    def create_dataset(self, name: str, *, description: str) -> Any:
        self.datasets.add(name)
        return self.read_dataset(dataset_name=name)

    def read_dataset(self, *, dataset_name: str) -> Any:
        return type("Dataset", (), {"id": dataset_name})()

    def list_examples(
        self, dataset_id: str | None = None, dataset_name: str | None = None
    ) -> list[_Example]:
        return list(self.examples.values())

    def read_project(self, *, project_name: str) -> Any:
        raise LookupError("no projects in the fake")

    def create_example(self, *, dataset_id: str, inputs, outputs, metadata) -> None:  # noqa: ANN001
        example = _Example(uuid.uuid4(), inputs, outputs, metadata)
        self.examples[example.id] = example
        self.calls.append(("create", metadata["scenario_id"]))

    def update_example(self, example_id: uuid.UUID, *, inputs, outputs, metadata) -> None:  # noqa: ANN001
        self.examples[example_id] = _Example(example_id, inputs, outputs, metadata)
        self.calls.append(("update", metadata["scenario_id"]))

    def delete_example(self, example_id: uuid.UUID) -> None:
        self.calls.append(("delete", self.examples.pop(example_id).metadata["scenario_id"]))


def test_dataset_sync_is_idempotent_and_keyed_by_scenario_id() -> None:
    client = _FakeLangSmith()
    first = [SCENARIOS["calendar_cancel"], SCENARIOS["knowledge_question"]]

    assert sync_dataset(client, "e2e", first) == "avansa-golden-e2e"
    assert sorted(client.calls) == [("create", "calendar_cancel"), ("create", "knowledge_question")]

    client.calls.clear()
    sync_dataset(client, "e2e", first)
    assert client.calls == []  # nothing changed → nothing written

    changed = SCENARIOS["calendar_cancel"].model_copy(update={"min_pass_rate": 1.0})
    sync_dataset(client, "e2e", [changed, SCENARIOS["calendar_reschedule"]])
    assert sorted(client.calls) == [
        ("create", "calendar_reschedule"),
        ("delete", "knowledge_question"),
        ("update", "calendar_cancel"),
    ]


def test_prompt_hash_is_stable_and_short() -> None:
    assert prompt_hash() == prompt_hash()
    assert len(prompt_hash()) == PROMPT_HASH_CHARS


def test_usage_totals_merge_into_meter() -> None:
    meter = SpendMeter(budget_usd=None)
    run_usage = UsageTotals()
    run_usage.add("gpt-4o-mini", 1_000_000, 0)
    meter.usage.merge(run_usage)
    assert meter.spent_usd == pytest.approx(0.15)


async def test_scenario_subset_syncs_whole_suite_but_runs_only_the_subset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--scenario must not delete the rest of the dataset (it would orphan old experiments)."""
    import langsmith

    from evals.run_langsmith import run_langsmith

    captured: dict[str, Any] = {}

    class _Results:
        experiment_name = "exp"

        def __aiter__(self) -> Any:
            async def _empty() -> Any:
                for _ in ():
                    yield _

            return _empty()

    async def _fake_aevaluate(target: Any, data: Any, **_kwargs: Any) -> _Results:
        captured["data"] = data
        return _Results()

    monkeypatch.setattr(langsmith, "aevaluate", _fake_aevaluate)
    client = _FakeLangSmith()
    subset = [SCENARIOS["calendar_cancel"]]

    await run_langsmith(
        client,
        "e2e",
        subset,
        1,
        False,
        1,
        SpendMeter(None),
        "prefix",
        {"model": "m", "prompt_hash": "h"},
    )

    synced = {e.metadata["scenario_id"] for e in client.examples.values()}
    assert synced == {s.id for s in load_scenarios(tag="e2e")}
    assert [e.metadata["scenario_id"] for e in captured["data"]] == ["calendar_cancel"]


@pytest.mark.parametrize(
    ("errors", "expected_runs", "expected_error"),
    [
        ([None], 1, None),
        (["RateLimitError: 429", None], 2, None),
        (["RateLimitError: 429"] * 3, 3, "RateLimitError: 429"),
        (["APIConnectionError: boom"], 1, "APIConnectionError: boom"),
    ],
    ids=["clean", "rerun-then-pass", "gives-up", "other-errors-not-rerun"],
)
async def test_rate_limited_runs_are_rerun_not_scored(
    monkeypatch: pytest.MonkeyPatch,
    errors: list[str | None],
    expected_runs: int,
    expected_error: str | None,
) -> None:
    """A run that died of a provider 429 says nothing about the agent: it is
    rerun (up to RATE_LIMIT_RERUNS times), and any other error is not."""
    from evals import experiment
    from evals.harness import RunResult

    remaining = list(errors)
    calls: list[str] = []  # scenario id of each run_scenario call

    async def _fake_run(scenario: Any, _driver: Any, **_kwargs: Any) -> RunResult:
        calls.append(scenario.id)
        return RunResult(scenario_id=scenario.id, error=remaining.pop(0))

    monkeypatch.setattr(experiment, "run_scenario", _fake_run)
    monkeypatch.setattr(experiment, "RATE_LIMIT_COOLDOWN_S", 0)

    outcome = await experiment.execute_scenario(SCENARIOS["calendar_cancel"], judge=False)

    assert len(calls) == expected_runs
    assert outcome["error"] == expected_error
    assert outcome["passed"] is (expected_error is None)
    assert outcome["rate_limit_reruns"] == expected_runs - 1
