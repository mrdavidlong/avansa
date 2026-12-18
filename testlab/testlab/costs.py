"""What the lab spends on model calls, and the monthly cap that stops it.

Every paid round is added to the same file the API's evals use
(``~/.avansa/eval-costs.jsonl``, see api/evals/cost_log.py), so one file shows the total.
The lab's own lines start ``testlab`` in their "what" field, and only those count
towards the lab's cap. Judges run on the Claude subscription and cost nothing per call.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from testlab.errors import RoundRefusedError

DEFAULT_LOG = Path.home() / ".avansa" / "eval-costs.jsonl"
LOG_PATH_ENV = "AVANSA_EVAL_COST_LOG"  # points the log elsewhere; the unit tests use it
CAP_ENV = "TESTLAB_MONTHLY_CAP_USD"
# Dollars the lab may spend in a calendar month. Set by David for building and proving the
# lab (2026-12-14); a round that would pass it doesn't start.
DEFAULT_MONTHLY_CAP_USD = 10.0
# Used to check a round fits under the cap before it starts. Measured runs cost about
# $0.002 (Haiku agent plus gpt-4o-mini customer, 2026-12-14); this allows for long chats.
ESTIMATED_USD_PER_RUN = 0.01

# Dollars per million tokens, list prices. Key: model id → (input, cached input, output).
PRICES_PER_MILLION: dict[str, tuple[float, float, float]] = {
    "claude-haiku-5-5": (0.10, 0.01, 0.50),
    "gpt-4o-mini": (0.15, 0.075, 0.60),
    "gpt-4o": (2.50, 1.25, 10.00),
    "text-embedding-3-small": (0.02, 0.02, 0.0),
}
# A model missing from the table is priced high rather than free, so the cap still bites.
UNKNOWN_MODEL_PRICES = (5.00, 0.50, 25.00)


def price(model: str, input_tokens: int, cached_tokens: int, output_tokens: int) -> float:
    """Dollars for one batch of tokens.

    Args:
        model: Model id; dated ids like ``gpt-4o-mini-2024-07-18`` match their base name.
        input_tokens: All input tokens, cached ones included.
        cached_tokens: How many of the input tokens were read from the provider's cache.
        output_tokens: Tokens the model wrote.

    Returns:
        Estimated dollars. Cache writes are priced as plain input, so Anthropic's small
        extra charge for writing the cache is not counted.
    """
    rates = next(
        (
            PRICES_PER_MILLION[name]
            for name in sorted(PRICES_PER_MILLION, key=len, reverse=True)
            if model == name or model.startswith(f"{name}-")
        ),
        UNKNOWN_MODEL_PRICES,
    )
    input_rate, cached_rate, output_rate = rates
    uncached = max(input_tokens - cached_tokens, 0)
    return (uncached * input_rate + cached_tokens * cached_rate + output_tokens * output_rate) / 1e6


def log_path() -> Path:
    """Where the shared cost log is."""
    return Path(os.environ.get(LOG_PATH_ENV) or DEFAULT_LOG)


def monthly_cap() -> float:
    """The lab's monthly cap in dollars (``TESTLAB_MONTHLY_CAP_USD`` overrides the default)."""
    return float(os.environ.get(CAP_ENV) or DEFAULT_MONTHLY_CAP_USD)


def _entries() -> list[dict[str, Any]]:
    """Every line of the shared log; a missing log is an empty one."""
    if not log_path().exists():
        return []
    return [json.loads(line) for line in log_path().read_text().splitlines() if line.strip()]


def spent_this_month(now: datetime | None = None) -> float:
    """Dollars the lab has logged since the 1st of this month (local time)."""
    now = now or datetime.now().astimezone()
    return sum(
        float(entry["cost_usd"])
        for entry in _entries()
        if str(entry.get("what", "")).startswith("testlab")
        and datetime.fromisoformat(entry["at"]).astimezone().strftime("%Y-%m")
        == now.strftime("%Y-%m")
    )


def check_budget(planned_runs: int) -> None:
    """Stop before a round that could pass the monthly cap.

    Raises:
        RoundRefusedError: Spent so far plus the round's estimate is over the cap.
    """
    spent, cap = spent_this_month(), monthly_cap()
    estimate = planned_runs * ESTIMATED_USD_PER_RUN
    if spent + estimate > cap:
        raise RoundRefusedError(
            f"Not starting: ${spent:.2f} spent this month + about ${estimate:.2f} for this round "
            f"would pass the ${cap:.2f} cap ({CAP_ENV} changes it)."
        )


def _branch() -> str:
    """The branch the lab is running from, for the log."""
    result = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() or "unknown"


def record_spend(cost_usd: float, models: list[str]) -> None:
    """Add one round's spend to the shared log. A log that can't be written only warns:
    the money is already spent, and the test result matters more."""
    if cost_usd <= 0:
        return
    entry = {
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "branch": _branch(),
        "what": "testlab " + " ".join(sys.argv[1:]),
        "models": models,
        "cost_usd": round(cost_usd, 6),
    }
    try:
        log_path().parent.mkdir(parents=True, exist_ok=True)
        with log_path().open("a") as log_file:
            log_file.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"⚠ couldn't record ${cost_usd:.4f} in {log_path()}: {exc}", file=sys.stderr)
