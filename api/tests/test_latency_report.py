"""Tests for scripts/latency_report.py (offline; fake LangSmith runs).

Planned cases: turn/LLM/tool durations grouped under the enclosing chat_turn
(including nested spans); tool calls counted per turn (0 for a turn without
tools); business_id filter keeps only that tenant's turns and their spans;
spans outside any chat_turn ignored; vapi_tool spans reported by name;
unfinished runs skipped; percentile edge cases; table renders every category.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from scripts.latency_report import fetch_runs, percentile, render_table, summarize_runs

T0 = datetime(2026, 9, 30, 8, 0, tzinfo=UTC)


def _run(name, run_type, ms, parent=None, business_id=None, finished=True):  # noqa: ANN001, ANN202
    return SimpleNamespace(
        id=uuid.uuid4(),
        parent_run_id=parent.id if parent else None,
        name=name,
        run_type=run_type,
        start_time=T0,
        end_time=T0 + timedelta(milliseconds=ms) if finished else None,
        extra={"metadata": {"business_id": business_id}} if business_id else {},
    )


@pytest.fixture
def runs() -> list[SimpleNamespace]:
    target = _run("AsyncTarget", "chain", 9000)
    turn_a = _run("chat_turn", "chain", 3000, parent=target, business_id="biz-a")
    agent_a = _run("agent", "chain", 2900, parent=turn_a)
    llm_a1 = _run("ChatOpenAI", "llm", 1200, parent=agent_a)
    tools_a = _run("tools", "chain", 400, parent=turn_a)
    tool_a1 = _run("create_lead", "tool", 100, parent=tools_a)
    tool_a2 = _run("get_availability", "tool", 300, parent=tools_a)
    turn_b = _run("chat_turn", "chain", 1000, business_id="biz-b")
    llm_b = _run("ChatOpenAI", "llm", 800, parent=turn_b)
    stray_llm = _run("ChatAnthropic", "llm", 5000, parent=target)  # the judge: not in a turn
    vapi = _run("vapi_tool:create_lead", "chain", 250, business_id="biz-a")
    unfinished = _run("chat_turn", "chain", 0, finished=False)
    return [
        target,
        turn_a,
        agent_a,
        llm_a1,
        tools_a,
        tool_a1,
        tool_a2,
        turn_b,
        llm_b,
        stray_llm,
        vapi,
        unfinished,
    ]


def test_groups_spans_under_their_chat_turn(runs: list[SimpleNamespace]) -> None:
    categories = summarize_runs(runs)

    assert sorted(categories["chat_turn"]) == [1000, 3000]
    assert sorted(categories["llm"]) == [800, 1200]  # judge call excluded
    assert categories["tool:create_lead"] == [100]
    assert categories["tool:get_availability"] == [300]
    assert sorted(categories["tool_calls_per_turn"]) == [0.0, 0.0, 2.0]
    assert categories["vapi_tool:create_lead"] == [250]


def test_business_filter(runs: list[SimpleNamespace]) -> None:
    categories = summarize_runs(runs, business_id="biz-b")

    assert categories["chat_turn"] == [1000]
    assert categories["llm"] == [800]
    assert "tool:create_lead" not in categories
    assert categories["tool_calls_per_turn"] == [0.0]
    assert "vapi_tool:create_lead" not in categories


@pytest.mark.parametrize(
    ("values", "pct", "expected"),
    [([], 50, None), ([4.0], 95, 4.0), ([1, 2, 3, 4], 50, 2), ([1, 2, 3, 4], 95, 4)],
)
def test_percentile(values: list[float], pct: float, expected: float | None) -> None:
    assert percentile(values, pct) == expected


def test_table_lists_every_category(runs: list[SimpleNamespace]) -> None:
    table = render_table(summarize_runs(runs))

    for key in (
        "chat_turn",
        "llm",
        "tool:create_lead",
        "vapi_tool:create_lead",
        "tool_calls_per_turn",
    ):
        assert key in table
    assert "3,000 ms" in table


def test_empty_input_renders_dashes() -> None:
    table = render_table(summarize_runs([]))
    assert "chat_turn" in table and "-" in table


def test_fetch_runs_caps_total_without_sending_a_page_limit() -> None:
    """The API rejects limit > 100 (it is the page size), so cap client-side."""
    calls: list[dict] = []

    class _Client:
        def list_runs(self, **kwargs):  # noqa: ANN003, ANN202
            calls.append(kwargs)
            return iter(range(250))

    assert fetch_runs(_Client(), "proj", T0, max_runs=120) == list(range(120))
    assert "limit" not in calls[0]
