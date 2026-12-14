"""CLI: sync the golden set to LangSmith datasets and run eval experiments.

Usage (from api/; see docs/EVALS.md)::

    uv run python -m evals.run_langsmith e2e --scenario calendar_cancel --budget-usd 1
    uv run python -m evals.run_langsmith component --all --budget-usd 1   # T2b, N=3
    uv run python -m evals.run_langsmith e2e --all --budget-usd 6         # T3, N=3, judged

It costs real money, so it refuses to start without naming what to run
(``--scenario`` or ``--all``) and a spending cap (``--budget-usd``).

What it does:
1. Loads the scenario files (the source of truth) for the suite.
2. ``--backend langsmith`` (default ``auto``: LangSmith when an API key is set):
   upserts the dataset (``avansa-golden-<suite>``, keyed by scenario id —
   idempotent), then runs ``langsmith.aevaluate`` with the scenario runner as
   the target, per-run evaluators (pass, each check, each judge criterion,
   latency, cost) and summary evaluators (pass rate, p50/p95 turn latency,
   total cost). Experiment name = ``<suite>-<model>-p<prompt hash>``; metadata
   carries model, prompt hash, git sha. ``--backend local`` runs the same
   target/evaluators in a plain loop with tracing off.
3. Prints and writes a markdown report (and raw outcomes JSON) to
   ``evals/results/`` and exits non-zero if any scenario's pass rate is below
   its ``min_pass_rate`` — the CI gate.

Every run uses a fresh isolated DB and never sends SMS (evals/harness.py).
Spend is estimated from token usage; ``--budget-usd`` stops launching runs
once the cap is reached.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import settings
from evals import subscription_judge
from evals.experiment import (
    BudgetExceededError,
    SpendMeter,
    execute_scenario,
    outcome_feedback,
    render_report,
    skipped_outcome,
    summarize,
    summary_feedback,
)
from evals.harness import patient_production_model
from evals.judge import JUDGE_MODEL, JudgeBackend
from evals.schema import Scenario, load_scenarios

API_DIR = Path(__file__).resolve().parents[1]
RESULTS_DIR = Path(__file__).parent / "results"
PROMPT_TEMPLATE = API_DIR / "app" / "agents" / "config" / "templates" / "concierge.j2"
DATASET_PREFIX = "avansa-golden-"
DEFAULT_REPETITIONS = 3
DEFAULT_MAX_CONCURRENCY = 2
PROMPT_HASH_CHARS = 8
SUITES: tuple[str, ...] = ("component", "e2e")


# ── Identity of what is being evaluated ─────────────────────────


def prompt_hash() -> str:
    """Short hash of everything the model is *instructed* by: template + tool descriptions.

    Hashes the raw concierge.j2 template, not a rendered prompt — a rendered
    prompt embeds today's date, which would give every day a new hash. Tool
    docstrings are included because they are sent to the model as tool
    descriptions on every request (tasks/lessons.md L20): editing one is a
    prompt change.
    """
    from app.agents import tools as tools_package

    digest = hashlib.sha256(PROMPT_TEMPLATE.read_bytes())
    for name in sorted(tools_package.__all__):
        tool = getattr(tools_package, name)
        if hasattr(tool, "description"):
            digest.update(f"{tool.name}\n{tool.description}".encode())
    return digest.hexdigest()[:PROMPT_HASH_CHARS]


def git_sha() -> str:
    """Short SHA of HEAD, with ``-dirty`` when the tree has uncommitted changes."""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            cwd=API_DIR,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "."],
            capture_output=True,
            text=True,
            check=True,
            cwd=API_DIR,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return f"{sha}-dirty" if dirty else sha


# ── LangSmith dataset sync ──────────────────────────────────────


def _example_payload(scenario: Scenario) -> dict[str, Any]:
    """The dataset copy of a scenario: inputs name it, outputs hold the expectations."""
    return {
        "inputs": {"scenario_id": scenario.id},
        "outputs": {
            "expected": [check.model_dump() for check in scenario.expected],
            "min_pass_rate": scenario.min_pass_rate,
        },
        "metadata": {
            "scenario_id": scenario.id,
            "booking_mode": scenario.booking_mode,
            "tags": list(scenario.tags),
            "description": scenario.description,
        },
    }


def sync_dataset(client: Any, suite: str, scenarios: list[Scenario]) -> str:
    """Upsert ``avansa-golden-<suite>`` from the scenario files; return its name.

    Idempotent and keyed by scenario id: new scenarios are added, changed ones
    updated in place (so experiments keep comparing the same example ids),
    removed ones deleted. The JSON files stay the source of truth.
    """
    name = DATASET_PREFIX + suite
    if client.has_dataset(dataset_name=name):
        dataset = client.read_dataset(dataset_name=name)
    else:
        dataset = client.create_dataset(
            name,
            description=f"Avansa golden set ({suite}). Synced from api/evals/scenarios/*.json.",
        )
    existing = {
        (example.metadata or {}).get("scenario_id"): example
        for example in client.list_examples(dataset_id=dataset.id)
    }
    wanted = {scenario.id: _example_payload(scenario) for scenario in scenarios}
    for scenario_id, payload in wanted.items():
        example = existing.get(scenario_id)
        if example is None:
            client.create_example(dataset_id=dataset.id, **payload)
        elif (
            example.inputs != payload["inputs"]
            or example.outputs != payload["outputs"]
            or (example.metadata or {}) != payload["metadata"]
        ):
            client.update_example(example.id, **payload)
    for scenario_id, example in existing.items():
        if scenario_id not in wanted:
            client.delete_example(example.id)
    return name


# ── Running ─────────────────────────────────────────────────────


def _make_target(by_id: dict[str, Scenario], judge: JudgeBackend | None, meter: SpendMeter) -> Any:
    """The experiment target: scenario id in, outcome dict out."""

    async def target(inputs: dict[str, Any]) -> dict[str, Any]:
        scenario = by_id[inputs["scenario_id"]]
        try:
            return await execute_scenario(scenario, judge=judge, meter=meter)
        except BudgetExceededError as exc:
            return skipped_outcome(scenario, str(exc))

    return target


def _run_evaluator(outputs: dict[str, Any]) -> dict[str, Any]:
    """LangSmith per-run evaluator: all scores for one run."""
    return {"results": outcome_feedback(outputs)}


def _summary_evaluator(outputs: list[dict[str, Any]]) -> dict[str, Any]:
    """LangSmith summary evaluator: experiment-wide pass rate, latency, cost."""
    return {"results": summary_feedback([o for o in outputs if o])}


async def run_local(
    scenarios: list[Scenario],
    reps: int,
    judge: JudgeBackend | None,
    concurrency: int,
    meter: SpendMeter,
) -> list[dict[str, Any]]:
    """Run every scenario ``reps`` times in-process (no LangSmith upload)."""
    from langsmith.run_helpers import tracing_context

    target = _make_target({s.id: s for s in scenarios}, judge, meter)
    semaphore = asyncio.Semaphore(concurrency)

    async def one(scenario: Scenario) -> dict[str, Any]:
        async with semaphore:
            return await target({"scenario_id": scenario.id})

    with tracing_context(enabled=False):
        return await asyncio.gather(*(one(s) for s in scenarios for _ in range(reps)))


async def run_langsmith(
    client: Any,
    suite: str,
    scenarios: list[Scenario],
    reps: int,
    judge: JudgeBackend | None,
    concurrency: int,
    meter: SpendMeter,
    experiment_prefix: str,
    metadata: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Run the suite as a LangSmith experiment; return outcomes and links."""
    from langsmith import aevaluate

    # Always sync the whole suite: syncing only a --scenario subset would delete
    # the other examples and orphan earlier experiments' comparisons.
    dataset_name = sync_dataset(client, suite, load_scenarios(tag=suite))
    selected = {s.id for s in scenarios}
    examples = [
        example
        for example in client.list_examples(dataset_name=dataset_name)
        if (example.metadata or {}).get("scenario_id") in selected
    ]
    results = await aevaluate(
        _make_target({s.id: s for s in scenarios}, judge, meter),
        data=examples,
        evaluators=[_run_evaluator],
        summary_evaluators=[_summary_evaluator],
        experiment_prefix=experiment_prefix,
        description=f"Avansa {suite} evals — {metadata['model']} prompt {metadata['prompt_hash']}",
        metadata=metadata,
        num_repetitions=reps,
        max_concurrency=concurrency,
        client=client,
    )
    outcomes: list[dict[str, Any]] = []
    async for row in results:
        outcomes.append(row["run"].outputs or {})
    links = {"LangSmith dataset": dataset_name, "LangSmith experiment": results.experiment_name}
    try:
        project = client.read_project(project_name=results.experiment_name)
        links["LangSmith experiment"] = f"{results.experiment_name} — {project.url}"
    except Exception as exc:  # the experiment itself succeeded; only the link failed
        links["LangSmith experiment (link lookup failed)"] = str(exc)
    return outcomes, links


def _choose_backend(requested: str) -> str:
    if requested != "auto":
        return requested
    has_key = bool(os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY"))
    return "langsmith" if has_key else "local"


def _choose_judge(requested: str) -> JudgeBackend:
    """Where to grade, from ``--judge``. Stops the run if a subscription was asked for by
    name but the CLI isn't signed in, rather than quietly billing the API."""
    if requested == "api":
        return "api"
    if subscription_judge.is_signed_in():
        return "subscription"
    if requested == "subscription":
        raise SystemExit("The claude CLI isn't signed in to a subscription: `claude auth login`.")
    return "api"


def _positive_usd(text: str) -> float:
    """A dollar amount above zero (argparse reports the error otherwise)."""
    amount = float(text)
    # Written this way round so "nan" is refused too: it would never reach the cap.
    if not 0 < amount < float("inf"):
        raise argparse.ArgumentTypeError("must be more than 0")
    return amount


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Command-line options (see module docstring)."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("suite", choices=SUITES)
    parser.add_argument("--reps", type=int, default=DEFAULT_REPETITIONS)
    parser.add_argument("--backend", choices=("auto", "langsmith", "local"), default="auto")
    parser.add_argument(
        "--provider",
        choices=("openai", "anthropic"),
        # Not read from .env: a laptop's .env follows LLM_PROVIDER, so evals would grade
        # gpt-4o, which customers no longer get and which costs about 50 times more.
        default="anthropic",
        help="Agent-under-test provider (default: the one production web chat runs on).",
    )
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--scenario", action="append", default=[], help="Only these ids.")
    which.add_argument("--all", action="store_true", help="Every scenario in the suite.")
    parser.add_argument("--max-concurrency", type=int, default=DEFAULT_MAX_CONCURRENCY)
    parser.add_argument("--budget-usd", type=_positive_usd, required=True)
    parser.add_argument("--no-judge", action="store_true", help="Skip the LLM judge (e2e).")
    parser.add_argument(
        "--judge",
        choices=("auto", "subscription", "api"),
        default="auto",
        help="Who pays for grading. auto: the Claude Code subscription when the claude CLI "
        "is signed in to one, otherwise the API key.",
    )
    parser.add_argument("--no-gate", action="store_true", help="Exit 0 even below thresholds.")
    return parser.parse_args(argv)


async def _run_backend(
    backend: str,
    args: argparse.Namespace,
    scenarios: list[Scenario],
    judge: JudgeBackend | None,
    meter: SpendMeter,
    experiment_prefix: str,
    metadata: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Dispatch to the LangSmith or local backend; return outcomes and links."""
    if backend == "langsmith":
        from langsmith import Client

        return await run_langsmith(
            Client(),
            args.suite,
            scenarios,
            args.reps,
            judge,
            args.max_concurrency,
            meter,
            experiment_prefix,
            metadata,
        )
    outcomes = await run_local(scenarios, args.reps, judge, args.max_concurrency, meter)
    return outcomes, {}


async def main(argv: list[str]) -> int:
    """Run one suite; return the process exit code (1 = gate failed)."""
    args = parse_args(argv)
    # The agent reads settings.chat_model per turn; simulator and judge pin
    # their own models, so only the agent under test changes.
    settings.chat_llm_provider = args.provider
    scenarios = load_scenarios(tag=args.suite)
    if args.scenario:
        unknown = set(args.scenario) - {s.id for s in scenarios}
        if unknown:
            raise SystemExit(f"unknown {args.suite} scenario id(s): {sorted(unknown)}")
        scenarios = [s for s in scenarios if s.id in args.scenario]

    judge = None if args.suite != "e2e" or args.no_judge else _choose_judge(args.judge)
    model = settings.chat_model
    p_hash = prompt_hash()
    metadata = {
        "model": model,
        "provider": args.provider,
        "prompt_hash": p_hash,
        "git_sha": git_sha(),
        "suite": args.suite,
        "judge_model": JUDGE_MODEL if judge else None,
        "judge_paid_by": judge,
        "simulator_model": settings.openai_background_model if args.suite == "e2e" else None,
        "repetitions": args.reps,
    }
    experiment_prefix = f"{args.suite}-{model}-p{p_hash}"
    meter = SpendMeter(args.budget_usd)
    backend = _choose_backend(args.backend)
    print(
        f"▶ {args.suite}: {len(scenarios)} scenario(s) × {args.reps} on {model} "
        f"(prompt {p_hash}, backend {backend}, judge {judge or 'off'})",
        flush=True,
    )

    with patient_production_model():
        outcomes, links = await _run_backend(
            backend, args, scenarios, judge, meter, experiment_prefix, metadata
        )
    summary = summarize(outcomes, scenarios)

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    RESULTS_DIR.mkdir(exist_ok=True)
    stem = RESULTS_DIR / f"{experiment_prefix}-{stamp}"
    report = render_report(f"{experiment_prefix} ({stamp})", summary, links)
    stem.with_suffix(".md").write_text(report)
    stem.with_suffix(".json").write_text(
        json.dumps({"metadata": metadata, "links": links, "outcomes": outcomes}, indent=1)
    )
    print(report)
    print(f"Report: {stem.with_suffix('.md')}")
    if not summary.gate_ok and not args.no_gate:
        print("✖ gate failed: at least one scenario is below its min_pass_rate", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
