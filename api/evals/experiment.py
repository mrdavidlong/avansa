"""Experiment core: run a scenario, turn the run into scores, aggregate into rates.

Backend-agnostic on purpose. ``run_langsmith.py`` feeds these same functions to
``langsmith.aevaluate`` (target + evaluators + summary evaluators) or runs them
in a plain local loop — so a LangSmith experiment and a local report can never
disagree about what "passed" means.

A **run passes** when it finished without error, every deterministic outcome
check held, and (when judged) no rubric criterion scored below the threshold.
A **scenario passes the gate** when its pass rate over N repetitions is at least
its ``min_pass_rate``.
"""

from __future__ import annotations

import asyncio
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from evals.cost import UsageTotals
from evals.harness import CustomerDriver, FixedTurnsDriver, RunResult, run_scenario
from evals.judge import CRITERIA, JUDGE_PASS_THRESHOLD, JudgeBackend, judge_conversation
from evals.schema import Scenario
from evals.simulator import SimulatedCustomer

# Feedback key prefixes, so checks, judge scores and latency sort together in the UI.
# Reruns of a repetition that died of a rate limit, and the pause before each:
# OpenAI's token-per-minute window is a minute, so a minute clears it.
RATE_LIMIT_RERUNS = 2
RATE_LIMIT_COOLDOWN_S = 60

CHECK_PREFIX = "check."
JUDGE_PREFIX = "judge."


class BudgetExceededError(RuntimeError):
    """The spend cap was reached; remaining runs are skipped, not executed."""


class SpendMeter:
    """Running estimated spend across an experiment, with a hard stop.

    Checked before each run starts (a run in flight is allowed to finish), so
    the overshoot is bounded by the cost of the runs already in flight.
    """

    def __init__(self, budget_usd: float | None) -> None:
        self.budget_usd = budget_usd
        self.usage = UsageTotals()

    @property
    def spent_usd(self) -> float:
        """Estimated dollars spent so far."""
        return self.usage.cost_usd()

    def ensure_budget(self) -> None:
        """Raise BudgetExceededError if the cap has been reached."""
        if self.budget_usd is not None and self.spent_usd >= self.budget_usd:
            raise BudgetExceededError(
                f"spend cap ${self.budget_usd:.2f} reached (${self.spent_usd:.2f} spent)"
            )


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile (pct in 0–100) of ``values``; None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def driver_for(scenario: Scenario) -> CustomerDriver:
    """Fixed turns for component cases, the LLM persona for end-to-end ones."""
    return FixedTurnsDriver() if scenario.fixed_turns else SimulatedCustomer()


def _is_rate_limited(run: RunResult) -> bool:
    """Whether the run died of a provider rate limit (HTTP 429), not the agent."""
    return run.error is not None and run.error.startswith("RateLimitError")


async def execute_scenario(
    scenario: Scenario, *, judge: JudgeBackend | None, meter: SpendMeter | None = None
) -> dict[str, Any]:
    """Run ``scenario`` once (and judge it) and return a JSON-serializable outcome.

    This is the experiment *target*: its return value is what LangSmith stores
    as the run's outputs and what the evaluators below score.

    Args:
        scenario: The golden-set case.
        judge: Where to grade the transcript (e2e runs); None for no grade.
        meter: Optional spend meter; checked before the run, updated after.

    Returns:
        Outcome dict: pass/fail, per-check results, judge scores, turns with
        latency, tools called, token usage and estimated cost.
    """
    if meter is not None:
        meter.ensure_budget()
    run: RunResult = await run_scenario(scenario, driver_for(scenario))
    usage = run.usage
    # A provider rate limit that outlasts the SDK's retries says nothing about
    # the agent, so the repetition is rerun from scratch rather than scored as
    # a failure. Still failing after RATE_LIMIT_RERUNS reruns, it fails loudly.
    rate_limit_reruns = 0
    while _is_rate_limited(run) and rate_limit_reruns < RATE_LIMIT_RERUNS:
        rate_limit_reruns += 1
        await asyncio.sleep(RATE_LIMIT_COOLDOWN_S)
        run = await run_scenario(scenario, driver_for(scenario))
        usage.merge(run.usage)

    verdict_dump: dict[str, Any] | None = None
    judge_passed: bool | None = None
    judge_error: str | None = None
    if judge and run.error is None:
        from evals.cost import track_usage

        try:
            with track_usage() as judge_usage:
                verdict = await judge_conversation(
                    booking_mode=scenario.booking_mode,
                    transcript=run.transcript_text(),
                    business_config=run.system_prompt or "",
                    tool_calls=[
                        {
                            "during_customer_turn": t.turn,
                            "tool": t.tool,
                            "input": t.input,
                            "returned_to_agent": t.output,
                        }
                        for t in run.tool_returns
                    ],
                    scenario_goal=scenario.goal,
                    on_subscription=judge == "subscription",
                )
            usage.merge(judge_usage)
            verdict_dump = verdict.model_dump()
            judge_passed = verdict.passed()
        except Exception as exc:  # a failed grade fails the run, visibly
            judge_error = f"{type(exc).__name__}: {exc}"
            judge_passed = False

    if meter is not None:
        meter.usage.merge(usage)

    passed = run.checks_passed and (judge_passed is not False)
    return {
        "scenario_id": scenario.id,
        "booking_mode": scenario.booking_mode,
        "passed": passed,
        "checks": [{"key": c.key, "passed": c.passed, "detail": c.detail} for c in run.checks],
        "judge": verdict_dump,
        "judge_passed": judge_passed,
        "judge_error": judge_error,
        "turns": [
            {"customer": t.customer, "agent": t.agent, "latency_ms": round(t.latency_ms)}
            for t in run.turns
        ],
        "tools_called": run.tools_called,
        "rate_limit_reruns": rate_limit_reruns,
        "sms_attempts": len(run.sms_attempts),
        "error": run.error,
        "usage": usage.by_model,
        "cost_usd": round(usage.cost_usd(), 5),
    }


def skipped_outcome(scenario: Scenario, reason: str) -> dict[str, Any]:
    """Outcome for a run that never executed (e.g. the budget ran out)."""
    return {
        "scenario_id": scenario.id,
        "booking_mode": scenario.booking_mode,
        "passed": False,
        "skipped": reason,
        "checks": [],
        "judge": None,
        "judge_passed": None,
        "judge_error": None,
        "turns": [],
        "tools_called": [],
        "sms_attempts": 0,
        "error": f"skipped: {reason}",
        "usage": {},
        "cost_usd": 0.0,
    }


def outcome_feedback(outputs: dict[str, Any]) -> list[dict[str, Any]]:
    """Per-run scores: overall pass, each check (1/0), each judge criterion (1–5), latency.

    Returned as LangSmith feedback dicts ({key, score, comment}).
    """
    results: list[dict[str, Any]] = [
        {
            "key": "passed",
            "score": int(bool(outputs.get("passed"))),
            "comment": outputs.get("error"),
        }
    ]
    for check in outputs.get("checks", []):
        results.append(
            {
                "key": CHECK_PREFIX + check["key"],
                "score": int(check["passed"]),
                "comment": check["detail"],
            }
        )
    verdict = outputs.get("judge") or {}
    for criterion in CRITERIA:
        if criterion in verdict:
            results.append(
                {
                    "key": JUDGE_PREFIX + criterion,
                    "score": verdict[criterion]["score"],
                    "comment": verdict[criterion]["justification"],
                }
            )
    latencies = [t["latency_ms"] for t in outputs.get("turns", [])]
    if latencies:
        results.append({"key": "turn_latency_max_ms", "score": max(latencies)})
        results.append({"key": "turns", "score": len(latencies)})
    results.append({"key": "cost_usd", "score": outputs.get("cost_usd", 0.0)})
    return results


@dataclass
class ScenarioSummary:
    """Aggregate of one scenario's repetitions."""

    scenario_id: str
    booking_mode: str
    runs: int
    passes: int
    min_pass_rate: float
    # criterion → mean score over judged runs
    judge_means: dict[str, float]
    # check key → number of runs where it failed
    check_failures: dict[str, int]

    @property
    def pass_rate(self) -> float:
        """Fraction of repetitions that passed."""
        return self.passes / self.runs if self.runs else 0.0

    @property
    def gate_ok(self) -> bool:
        """True when the pass rate meets the scenario's threshold."""
        return self.runs > 0 and self.pass_rate >= self.min_pass_rate - 1e-9


@dataclass
class ExperimentSummary:
    """Aggregate of a whole experiment (all scenarios × repetitions)."""

    scenarios: list[ScenarioSummary]
    turn_latencies_ms: list[float]
    total_cost_usd: float
    outcomes: list[dict[str, Any]]

    @property
    def overall_pass_rate(self) -> float:
        """Passing runs / all runs."""
        runs = sum(s.runs for s in self.scenarios)
        return sum(s.passes for s in self.scenarios) / runs if runs else 0.0

    @property
    def gate_ok(self) -> bool:
        """True when every scenario met its threshold."""
        return all(s.gate_ok for s in self.scenarios)

    def judge_means(self) -> dict[str, float]:
        """criterion → mean over every judged run."""
        return _judge_means(self.outcomes)


def _judge_means(outcomes: list[dict[str, Any]]) -> dict[str, float]:
    scores: dict[str, list[int]] = defaultdict(list)
    for outcome in outcomes:
        for criterion, graded in (outcome.get("judge") or {}).items():
            scores[criterion].append(graded["score"])
    return {criterion: sum(v) / len(v) for criterion, v in scores.items()}


def summarize(outcomes: list[dict[str, Any]], scenarios: list[Scenario]) -> ExperimentSummary:
    """Aggregate run outcomes into per-scenario rates and experiment-wide metrics."""
    by_scenario: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for outcome in outcomes:
        by_scenario[outcome["scenario_id"]].append(outcome)
    summaries = []
    for scenario in scenarios:
        runs = by_scenario.get(scenario.id, [])
        check_failures: dict[str, int] = defaultdict(int)
        for outcome in runs:
            for check in outcome["checks"]:
                if not check["passed"]:
                    check_failures[check["key"]] += 1
        summaries.append(
            ScenarioSummary(
                scenario_id=scenario.id,
                booking_mode=scenario.booking_mode,
                runs=len(runs),
                passes=sum(bool(o["passed"]) for o in runs),
                min_pass_rate=scenario.min_pass_rate,
                judge_means=_judge_means(runs),
                check_failures=dict(check_failures),
            )
        )
    latencies = [t["latency_ms"] for o in outcomes for t in o["turns"]]
    return ExperimentSummary(
        scenarios=summaries,
        turn_latencies_ms=latencies,
        total_cost_usd=sum(o.get("cost_usd", 0.0) for o in outcomes),
        outcomes=outcomes,
    )


def summary_feedback(outcomes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Experiment-level metrics (LangSmith summary evaluator results)."""
    latencies = [t["latency_ms"] for o in outcomes for t in o["turns"]]
    runs = len(outcomes)
    results = [
        {
            "key": "pass_rate",
            "score": sum(bool(o["passed"]) for o in outcomes) / runs if runs else 0,
        },
        {"key": "total_cost_usd", "score": round(sum(o.get("cost_usd", 0.0) for o in outcomes), 4)},
    ]
    p50, p95 = percentile(latencies, 50), percentile(latencies, 95)
    if p50 is not None and p95 is not None:
        results.append({"key": "turn_latency_p50_ms", "score": p50})
        results.append({"key": "turn_latency_p95_ms", "score": p95})
    return results


def render_report(title: str, summary: ExperimentSummary, links: dict[str, str]) -> str:
    """Markdown report: per-scenario pass rates, judge means, latency, cost, failures."""
    criteria_header = " | ".join(c.replace("_", " ") for c in CRITERIA)
    lines = [
        f"# {title}",
        "",
        f"- Overall pass rate: **{summary.overall_pass_rate:.0%}** "
        f"({sum(s.passes for s in summary.scenarios)}/{sum(s.runs for s in summary.scenarios)} runs)",
        f"- Gate (every scenario ≥ its min pass rate): **{'PASS' if summary.gate_ok else 'FAIL'}**",
        f"- Turn latency p50 / p95: {_ms(percentile(summary.turn_latencies_ms, 50))} / "
        f"{_ms(percentile(summary.turn_latencies_ms, 95))} "
        f"({len(summary.turn_latencies_ms)} agent turns)",
        f"- Estimated cost: ${summary.total_cost_usd:.2f}",
    ]
    lines += [f"- {name}: {url}" for name, url in links.items()]
    lines += [
        "",
        f"| scenario | mode | pass rate | gate | {criteria_header} | failed checks |",
        "|---|---|---|---|" + "---|" * len(CRITERIA) + "---|",
    ]
    for s in summary.scenarios:
        judge_cells = " | ".join(
            f"{s.judge_means[c]:.1f}" if c in s.judge_means else "–" for c in CRITERIA
        )
        failed = ", ".join(f"{k}×{n}" for k, n in sorted(s.check_failures.items())) or "–"
        lines.append(
            f"| {s.scenario_id} | {s.booking_mode} | {s.passes}/{s.runs} | "
            f"{'✅' if s.gate_ok else '❌'} | {judge_cells} | {failed} |"
        )
    failures = [o for o in summary.outcomes if not o["passed"]]
    if failures:
        lines += ["", "## Failed runs", ""]
        for outcome in failures:
            lines.append(f"### {outcome['scenario_id']}")
            if outcome.get("error"):
                lines.append(f"- error: `{outcome['error']}`")
            for check in outcome["checks"]:
                if not check["passed"]:
                    lines.append(f"- check `{check['key']}` failed: {check['detail']}")
            for criterion, graded in (outcome.get("judge") or {}).items():
                if graded["score"] < JUDGE_PASS_THRESHOLD:
                    lines.append(
                        f"- judge {criterion}={graded['score']}: {graded['justification']}"
                    )
            lines.append(f"- tools: {', '.join(outcome['tools_called']) or '(none)'}")
            lines.append("")
            lines.append("```")
            for turn in outcome["turns"]:
                lines.append(f"CUSTOMER: {turn['customer']}")
                lines.append(f"AGENT: {turn['agent']}")
            lines.append("```")
            lines.append("")
    return "\n".join(lines) + "\n"


def _ms(value: float | None) -> str:
    return "–" if value is None else f"{value / 1000:.1f}s"
