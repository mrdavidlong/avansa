"""T2b component evals against the real model (billable — ``live_llm`` only).

Each component scenario replays its fixed customer turns through the real
agent ``EVAL_REPETITIONS`` times (default 3) and must pass at least
``min_pass_rate`` of them — a rate, not a single run, because the model is
non-deterministic. Run with ``uv run pytest -m live_llm tests/golden``; the
same cases also run as a LangSmith experiment via ``make eval-component``.
"""

from __future__ import annotations

import os

import pytest

from evals.harness import FixedTurnsDriver, run_scenario
from evals.schema import Scenario, load_scenarios

REPETITIONS = int(os.getenv("EVAL_REPETITIONS", "3"))
COMPONENT_SCENARIOS = load_scenarios(tag="component")

pytestmark = [
    pytest.mark.live_llm,
    pytest.mark.skipif(
        not os.getenv("OPENAI_API_KEY") and not os.getenv("ANTHROPIC_API_KEY"),
        reason="component evals need an LLM API key",
    ),
]


@pytest.mark.parametrize("scenario", COMPONENT_SCENARIOS, ids=lambda s: s.id)
async def test_component_decision_pass_rate(scenario: Scenario) -> None:
    runs = [await run_scenario(scenario, FixedTurnsDriver()) for _ in range(REPETITIONS)]
    passed = sum(run.checks_passed for run in runs)
    failures = [
        [f"{c.key}: {c.detail}" for c in run.checks if not c.passed] or [run.error]
        for run in runs
        if not run.checks_passed
    ]

    assert passed / REPETITIONS >= scenario.min_pass_rate, (
        f"{scenario.id}: {passed}/{REPETITIONS} passed; failures={failures}"
    )
