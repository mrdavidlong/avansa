"""One shared record of what paid AI tests cost, so separate runs can be added up.

Each paid test appends a line to a file outside the repo, shared by every worktree. On
2026-12-13 about $20 went on many small runs that each looked cheap; nothing showed the total.

Usage (from api/)::

    make eval-costs                          # the last 30 days, by day and branch
    uv run python -m evals.cost_log --days 7
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_LOG = Path.home() / ".avansa" / "eval-costs.jsonl"
# Points the log somewhere else; the unit tests use it.
LOG_PATH_ENV = "AVANSA_EVAL_COST_LOG"
DEFAULT_DAYS = 30


def log_path() -> Path:
    """Where the shared log is."""
    return Path(os.environ.get(LOG_PATH_ENV) or DEFAULT_LOG)


def _branch() -> str:
    """The git branch being tested, or "unknown" outside a repo."""
    result = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() or "unknown"


def record(cost_usd: float, models: list[str]) -> None:
    """Append one paid test to the log. Does nothing when it cost nothing.

    A log that can't be written prints a warning instead of failing: the test has already
    been paid for, and its result matters more.

    Args:
        cost_usd: Estimated dollars, at list prices.
        models: Names of the models that were called.
    """
    if cost_usd <= 0:
        return
    entry = {
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "branch": _branch(),
        # pytest names the running test here; the eval command is described by its options.
        "what": os.environ.get("PYTEST_CURRENT_TEST") or " ".join(sys.argv[1:]),
        "models": models,
        "cost_usd": round(cost_usd, 6),
    }
    try:
        log_path().parent.mkdir(parents=True, exist_ok=True)
        with log_path().open("a") as log_file:
            log_file.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"⚠ couldn't record ${cost_usd:.4f} in {log_path()}: {exc}", file=sys.stderr)


def render(entries: list[dict[str, Any]], since: datetime) -> str:
    """Totals by day and branch, newest day first, then one overall total.

    Args:
        entries: Log lines, as :func:`record` wrote them.
        since: Leave out anything older (timezone-aware).
    """
    # (ISO date, branch) -> [number of paid tests, dollars]
    totals: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0, 0.0])
    for entry in entries:
        if datetime.fromisoformat(entry["at"]) < since:
            continue
        row = totals[(entry["at"][:10], entry["branch"])]
        row[0] += 1
        row[1] += entry["cost_usd"]
    lines = [
        f"{day}  ${cost:>7.2f}  {int(count):>5} paid  {branch}"
        for (day, branch), (count, cost) in sorted(totals.items(), reverse=True)
    ]
    total = sum(cost for _count, cost in totals.values())
    return "\n".join([*lines, f"Total since {since:%Y-%m-%d}: ${total:.2f} (estimate)"])


def main() -> None:
    """Print the totals."""
    parser = argparse.ArgumentParser(description="What paid AI tests cost, by day and branch.")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    args = parser.parse_args()
    path = log_path()
    entries = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    print(render(entries, datetime.now().astimezone() - timedelta(days=args.days)))


if __name__ == "__main__":
    main()
