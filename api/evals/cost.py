"""Token usage → estimated dollar cost for eval runs.

Every LangChain chat-model call inside an eval (agent, simulated customer,
judge) reports ``usage_metadata``; ``track_usage`` collects it per model name
and ``UsageTotals.cost_usd`` prices it, including the provider's discount on
input it has already seen (prompt caching). Prices are list prices per million
tokens and are an *estimate* — the provider dashboards are the source of truth
for billing. Update the table when prices or models change; an unknown model is
priced at the most expensive known rate so it is over- rather than
under-counted against the spend cap.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from langchain_core.callbacks import get_usage_metadata_callback

from evals import cost_log

TOKENS_PER_MILLION = 1_000_000


@dataclass(frozen=True)
class ModelPrice:
    """List price in USD per million tokens."""

    input_per_m: float
    output_per_m: float
    # Price of input tokens the provider served from its prompt cache.
    cached_input_per_m: float


# Keyed by model-name prefix (providers append dates/variants to reported names).
# OpenAI: public list prices as of 2026-09 (estimate). Anthropic: from the
# Claude API model table (cached 2026-09-25).
MODEL_PRICES: dict[str, ModelPrice] = {
    "gpt-4o-mini": ModelPrice(0.15, 0.60, 0.075),
    "gpt-4o": ModelPrice(2.50, 10.00, 1.25),
    "claude-sonnet-4-6": ModelPrice(3.00, 15.00, 0.30),
    "claude-haiku-4-5": ModelPrice(1.00, 5.00, 0.10),
    # Up to 100,000 input tokens; our chats are far below that. Claude also adds 25%
    # the first time it stores text for reuse, which we don't count (under $0.001 a chat).
    "claude-haiku-5-5": ModelPrice(0.10, 0.50, 0.01),
}
_FALLBACK_PRICE = ModelPrice(
    max(p.input_per_m for p in MODEL_PRICES.values()),
    max(p.output_per_m for p in MODEL_PRICES.values()),
    max(p.cached_input_per_m for p in MODEL_PRICES.values()),
)


def price_for(model_name: str) -> ModelPrice:
    """Price for ``model_name`` by longest matching prefix, else the fallback."""
    matches = [prefix for prefix in MODEL_PRICES if model_name.startswith(prefix)]
    return MODEL_PRICES[max(matches, key=len)] if matches else _FALLBACK_PRICE


@dataclass
class UsageTotals:
    """Input/output/cached tokens per model name, accumulated across calls."""

    # model name as reported by the provider → [input tokens, output tokens,
    # how many of those input tokens came from the provider's prompt cache]
    by_model: dict[str, list[int]] = field(default_factory=dict)

    def add(
        self, model_name: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0
    ) -> None:
        """Accumulate one call's (or one batch's) usage.

        Args:
            model_name: Model name as the provider reports it.
            input_tokens: All input tokens, cached ones included.
            output_tokens: Tokens the model wrote.
            cached_tokens: The part of ``input_tokens`` billed at the cached price.
        """
        totals = self.by_model.setdefault(model_name, [0, 0, 0])
        totals[0] += input_tokens
        totals[1] += output_tokens
        totals[2] += cached_tokens

    def merge(self, other: UsageTotals) -> None:
        """Add every model's totals from ``other`` into this one."""
        for model_name, (tokens_in, tokens_out, cached) in other.by_model.items():
            self.add(model_name, tokens_in, tokens_out, cached)

    def cost_usd(self) -> float:
        """Estimated cost of everything accumulated so far."""
        total = 0.0
        for model_name, (tokens_in, tokens_out, cached) in self.by_model.items():
            price = price_for(model_name)
            total += (tokens_in - cached) * price.input_per_m / TOKENS_PER_MILLION
            total += cached * price.cached_input_per_m / TOKENS_PER_MILLION
            total += tokens_out * price.output_per_m / TOKENS_PER_MILLION
        return total


@contextmanager
def track_usage() -> Iterator[UsageTotals]:
    """Collect token usage of every LangChain chat-model call made inside the block.

    Uses LangChain's context-scoped usage callback, so concurrent runs each
    need their own ``with`` block (the harness wraps each run separately).
    The returned totals are filled in when the block exits, and added to the shared
    cost log (evals/cost_log.py).
    """
    totals = UsageTotals()
    with get_usage_metadata_callback() as callback:
        try:
            yield totals
        finally:
            # Also after a crash: those calls were still paid for.
            for model_name, usage in callback.usage_metadata.items():
                totals.add(
                    model_name,
                    int(usage.get("input_tokens", 0)),
                    int(usage.get("output_tokens", 0)),
                    int((usage.get("input_token_details") or {}).get("cache_read", 0)),
                )
            cost_log.record(totals.cost_usd(), list(totals.by_model))
