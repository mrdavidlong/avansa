"""Tests for eval cost estimation (evals/cost.py).

Planned cases: exact and dated model names price by prefix; the longer prefix
wins (gpt-4o-mini vs gpt-4o); unknown models use the most expensive rate;
totals merge across runs; zero usage costs nothing.
"""

from __future__ import annotations

import pytest

from evals.cost import MODEL_PRICES, UsageTotals, price_for


@pytest.mark.parametrize(
    ("model_name", "expected_key"),
    [
        ("gpt-4o", "gpt-4o"),
        ("gpt-4o-2024-08-06", "gpt-4o"),
        ("gpt-4o-mini-2024-07-18", "gpt-4o-mini"),
        ("claude-sonnet-4-6", "claude-sonnet-4-6"),
    ],
)
def test_price_by_prefix(model_name: str, expected_key: str) -> None:
    assert price_for(model_name) == MODEL_PRICES[expected_key]


def test_unknown_model_is_priced_at_the_highest_rate() -> None:
    price = price_for("mystery-model")
    assert price.input_per_m == max(p.input_per_m for p in MODEL_PRICES.values())
    assert price.output_per_m == max(p.output_per_m for p in MODEL_PRICES.values())


def test_cost_and_merge() -> None:
    first = UsageTotals()
    first.add("gpt-4o", 1_000_000, 100_000)  # $2.50 + $1.00
    second = UsageTotals()
    second.add("gpt-4o", 1_000_000, 0)  # $2.50
    second.add("claude-sonnet-4-6", 0, 1_000_000)  # $15.00
    first.merge(second)

    assert first.by_model["gpt-4o"] == [2_000_000, 100_000]
    assert first.cost_usd() == pytest.approx(21.0)


def test_zero_usage_costs_nothing() -> None:
    assert UsageTotals().cost_usd() == 0.0
