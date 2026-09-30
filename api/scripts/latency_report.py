"""Latency report from LangSmith traces: whole chat turn, LLM calls, each tool.

LangSmith already records start/end for every run and span, so this needs no
DB table: it pulls recent runs from one or more LangSmith projects and prints
p50 / p95 / max for

- ``chat_turn``  — one web-chat agent turn (the span run_chat_turn names),
- ``llm``        — each model call inside a turn,
- ``tool:<name>``— each tool execution,
- tool calls per turn (count distribution).

Voice runs inside Vapi, so voice latency (time-to-first-token, speech) lives in
Vapi's call analytics; the only voice-path latency we control is the tool
webhook, which shows up here as ``vapi_tool:<name>`` spans.

Usage (from api/)::

    uv run python scripts/latency_report.py                       # LANGCHAIN_PROJECT, last 24h
    uv run python scripts/latency_report.py --project e2e-gpt-4o-p48cf7ef4-9504f410
    uv run python scripts/latency_report.py --hours 168 --business-id <uuid>
"""

from __future__ import annotations

import argparse
import itertools
import math
import os
import sys
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from dotenv import load_dotenv

CHAT_TURN_SPAN = "chat_turn"
VAPI_TOOL_SPAN_PREFIX = "vapi_tool:"
DEFAULT_HOURS = 24
DEFAULT_LIMIT = 5000


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile (pct in 0–100); None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(pct / 100 * len(ordered))) - 1]


def _duration_ms(run: Any) -> float | None:
    if run.start_time is None or run.end_time is None:
        return None
    return (run.end_time - run.start_time).total_seconds() * 1000


def _business_id(run: Any) -> str | None:
    return ((run.extra or {}).get("metadata") or {}).get("business_id")


def _chat_turn_ancestor(run: Any, by_id: dict[Any, Any]) -> Any | None:
    """Nearest enclosing chat_turn span of ``run`` (walking parent links), if any."""
    parent_id = run.parent_run_id
    while parent_id is not None:
        parent = by_id.get(parent_id)
        if parent is None:
            return None
        if parent.name == CHAT_TURN_SPAN:
            return parent
        parent_id = parent.parent_run_id
    return None


def summarize_runs(runs: Iterable[Any], business_id: str | None = None) -> dict[str, list[float]]:
    """Group run durations into report categories.

    Args:
        runs: LangSmith Run objects (need id, parent_run_id, name, run_type,
            start_time, end_time, extra).
        business_id: Keep only chat turns tagged with this business (and the
            spans inside them); None keeps everything.

    Returns:
        category → list of values: durations in ms, except
        ``tool_calls_per_turn`` which holds counts.
    """
    runs = list(runs)
    by_id = {run.id: run for run in runs}
    turns = [r for r in runs if r.name == CHAT_TURN_SPAN]
    if business_id is not None:
        turns = [t for t in turns if _business_id(t) == business_id]
    kept_turn_ids = {t.id for t in turns}

    categories: dict[str, list[float]] = defaultdict(list)
    tool_calls: dict[Any, int] = {turn_id: 0 for turn_id in kept_turn_ids}
    for turn in turns:
        duration = _duration_ms(turn)
        if duration is not None:
            categories["chat_turn"].append(duration)
    for run in runs:
        duration = _duration_ms(run)
        if run.name.startswith(VAPI_TOOL_SPAN_PREFIX):
            if duration is not None and (business_id is None or _business_id(run) == business_id):
                categories[run.name].append(duration)
            continue
        if run.run_type not in ("llm", "tool"):
            continue
        turn = _chat_turn_ancestor(run, by_id)
        if turn is None or turn.id not in kept_turn_ids:
            continue
        if run.run_type == "llm":
            if duration is not None:
                categories["llm"].append(duration)
        else:
            tool_calls[turn.id] += 1
            if duration is not None:
                categories[f"tool:{run.name}"].append(duration)
    categories["tool_calls_per_turn"] = [float(n) for n in tool_calls.values()]
    return dict(categories)


def fetch_runs(client: Any, project: str, since: datetime, max_runs: int) -> list[Any]:
    """Up to ``max_runs`` runs of ``project`` started after ``since``.

    The SDK paginates on its own; its ``limit`` argument is sent as the page
    size, which the API caps at 100, so the total is capped here instead.
    """
    return list(
        itertools.islice(client.list_runs(project_name=project, start_time=since), max_runs)
    )


def render_table(categories: dict[str, list[float]]) -> str:
    """Fixed-width table: category, n, p50, p95, max."""

    def cell(value: float | None, is_count: bool) -> str:
        if value is None:
            return "-"
        return f"{value:.1f}" if is_count else f"{value:,.0f} ms"

    order = ["chat_turn", "llm"] + sorted(k for k in categories if k.startswith("tool:"))
    order += sorted(k for k in categories if k.startswith(VAPI_TOOL_SPAN_PREFIX))
    order += ["tool_calls_per_turn"]
    lines = [f"{'category':34} {'n':>5} {'p50':>11} {'p95':>11} {'max':>11}"]
    for key in order:
        values = categories.get(key, [])
        is_count = key == "tool_calls_per_turn"
        lines.append(
            f"{key:34} {len(values):>5} {cell(percentile(values, 50), is_count):>11} "
            f"{cell(percentile(values, 95), is_count):>11} "
            f"{cell(max(values) if values else None, is_count):>11}"
        )
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    """Fetch runs, summarize, print. Returns the exit code."""
    load_dotenv()
    parser = argparse.ArgumentParser(description="Latency report from LangSmith traces.")
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        help="LangSmith project / experiment name (repeatable). Default: $LANGCHAIN_PROJECT.",
    )
    parser.add_argument("--hours", type=float, default=DEFAULT_HOURS, help="Look-back window.")
    parser.add_argument("--business-id", default=None, help="Only this tenant's turns.")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="Max runs per project.")
    args = parser.parse_args(argv)

    projects = args.project or [os.getenv("LANGCHAIN_PROJECT") or os.getenv("LANGSMITH_PROJECT")]
    if not all(projects):
        parser.error("no --project given and LANGCHAIN_PROJECT is not set")

    from langsmith import Client

    client = Client()
    since = datetime.now(UTC) - timedelta(hours=args.hours)
    runs: list[Any] = []
    for project in projects:
        runs.extend(fetch_runs(client, project, since, args.limit))
    categories = summarize_runs(runs, business_id=args.business_id)
    print(f"Projects: {', '.join(projects)} | since {since:%Y-%m-%d %H:%M} UTC | {len(runs)} runs")
    print(render_table(categories))
    if not categories.get("chat_turn"):
        print("(no chat_turn spans found — is tracing on for this project?)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
