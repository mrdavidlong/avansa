"""The shared record of paid test costs, and the eval command's refusal to run unnamed.

Planned cases: a paid block is logged, a free one isn't, a crashed one is; totals by day and
branch, with old lines left out and an empty log; an unwritable log doesn't fail the test;
the eval command with a missing, zero, negative or not-a-number budget, with nothing named,
and with both a scenario and --all.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from evals import cost_log
from evals.cost import track_usage
from evals.run_langsmith import parse_args
from tests.golden.scripted_model import ScriptedChatModel


def _paid_call() -> None:
    """One fake gpt-4o call that reports a million input tokens ($2.50)."""
    reply = AIMessage(
        content="ok",
        usage_metadata={"input_tokens": 1_000_000, "output_tokens": 0, "total_tokens": 1_000_000},
        response_metadata={"model_name": "gpt-4o"},
    )
    ScriptedChatModel(steps=[reply]).invoke("hello")


def _logged() -> list[dict]:
    """Everything in the log so far."""
    path = cost_log.log_path()
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_paid_block_is_logged() -> None:
    """A block that called a model adds one line: its cost, model and running test."""
    with track_usage():
        _paid_call()

    (entry,) = _logged()
    assert entry["cost_usd"] == pytest.approx(2.5)
    assert entry["models"] == ["gpt-4o"]
    assert "test_paid_block_is_logged" in entry["what"]


def test_free_block_is_not_logged() -> None:
    """A block with no model calls leaves the log alone."""
    with track_usage():
        pass
    assert _logged() == []


def test_crashed_block_is_still_logged() -> None:
    """The call was paid for before the crash, so its cost is kept, and the crash isn't hidden."""
    with pytest.raises(ValueError, match="boom"), track_usage():
        _paid_call()
        raise ValueError("boom")
    assert [entry["cost_usd"] for entry in _logged()] == [pytest.approx(2.5)]


def test_unwritable_log_only_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A log path that can't be written prints a warning with the cost; the test goes on."""
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    monkeypatch.setenv(cost_log.LOG_PATH_ENV, str(blocker / "log.jsonl"))

    cost_log.record(1.25, ["gpt-4o"])

    assert "couldn't record $1.2500" in capsys.readouterr().err


def test_totals_by_day_and_branch() -> None:
    """Two runs on one branch are added up, the newest day comes first, and lines older than
    the period are left out. An empty log totals $0.00."""
    since = datetime(2026, 12, 1, tzinfo=UTC)
    entries = [
        {"at": "2026-11-30T12:00:00+00:00", "branch": "old", "cost_usd": 99.0},
        {"at": "2026-12-01T12:00:00+00:00", "branch": "a", "cost_usd": 1.0},
        {"at": "2026-12-02T12:00:00+00:00", "branch": "b", "cost_usd": 2.0},
        {"at": "2026-12-02T13:00:00+00:00", "branch": "b", "cost_usd": 0.5},
    ]
    newest, oldest, total = cost_log.render(entries, since).splitlines()
    assert newest.startswith("2026-12-02")
    assert "2.50" in newest
    assert "2 paid  b" in newest
    assert oldest.startswith("2026-12-01")
    assert "$3.50" in total
    assert "$0.00" in cost_log.render([], since)


@pytest.mark.parametrize(
    "options",
    [
        pytest.param([], id="nothing-named"),
        pytest.param(["--all"], id="no-budget"),
        pytest.param(["--budget-usd", "1"], id="budget-but-nothing-named"),
        pytest.param(["--all", "--budget-usd", "0"], id="zero-budget"),
        pytest.param(["--all", "--budget-usd=-1"], id="negative-budget"),
        pytest.param(["--all", "--budget-usd", "nan"], id="not-a-number-budget"),
        pytest.param(["--all", "--budget-usd", "inf"], id="endless-budget"),
        pytest.param(["--all", "--scenario", "x", "--budget-usd", "1"], id="all-and-one"),
    ],
)
def test_eval_command_refuses(options: list[str]) -> None:
    """The paid command stops before any AI call unless it names what to run and a cap."""
    with pytest.raises(SystemExit):
        parse_args(["e2e", *options])


@pytest.mark.parametrize(
    "options", [["--all"], ["--scenario", "a", "--scenario", "b"]], ids=["all", "two-scenarios"]
)
def test_eval_command_accepts(options: list[str]) -> None:
    """Named scenarios (or --all) plus a budget are enough to run."""
    args = parse_args(["e2e", *options, "--budget-usd", "1.5"])
    assert args.budget_usd == 1.5


@pytest.mark.parametrize(
    ("options", "provider"),
    [
        pytest.param([], "anthropic", id="default-is-what-customers-get"),
        pytest.param(["--provider", "openai"], "openai", id="openai-by-name"),
    ],
)
def test_evals_test_the_production_provider(options: list[str], provider: str) -> None:
    """Without --provider, evals run the provider production web chat uses (Claude),
    whatever the local .env says; another one has to be asked for."""
    args = parse_args(["e2e", "--all", "--budget-usd", "1", *options])
    assert args.provider == provider
