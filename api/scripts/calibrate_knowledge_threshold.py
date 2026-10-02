"""Calibrate search_knowledge's confidence threshold against real knowledge bases.

For a fixed set of questions per business — some the knowledge base answers,
some related to the business but NOT covered by it, some off-topic — embeds
each question and measures its best (top-1) cosine similarity against that
business's embedded chunks. Prints each score and the per-category spread, and
suggests a threshold between the highest "not covered" score and the lowest
"covered" one. The chosen value, and the numbers behind it, are recorded next
to ``MIN_KNOWLEDGE_SIMILARITY`` in app/agents/tools/search_knowledge.py and in
docs/EVALS.md.

Needs Postgres with pgvector and embedded chunks (the dev DB after
``make seed`` + ``scripts/onboard_business.py --all``) and OPENAI_API_KEY. Read-only.

Usage (from api/)::

    uv run python scripts/calibrate_knowledge_threshold.py
"""

from __future__ import annotations

import asyncio
import statistics
import sys
import uuid
from dataclasses import dataclass

from dotenv import load_dotenv
from sqlalchemy import text

# category → question list, per business id. "covered" questions are answered
# by that business's knowledge base; "not_covered" are plausible for the
# business but absent from its KB (the dangerous case: a weak match tempts the
# model to improvise); "off_topic" are unrelated.
QUESTION_SETS: dict[uuid.UUID, dict[str, list[str]]] = {
    # Mike's HVAC — 3 short sources (service area, pricing, FAQ/policies).
    uuid.UUID("22222222-2222-2222-2222-222222222222"): {
        "covered": [
            "Do you offer financing?",
            "Is there a senior discount?",
            "Which cities do you serve?",
            "How much does an AC tune-up cost?",
            "Do you work on Trane systems?",
            "What is your cancellation policy?",
            "Do you pull permits for a new system?",
            "Can I get same-day service?",
        ],
        "not_covered": [
            "Do you install solar panels?",
            "Do you clean air ducts?",
            "Do you offer a maintenance membership plan?",
            "Are your technicians NATE certified?",
            "Do you install water heaters?",
            "What warranty do you give on repairs?",
        ],
        "off_topic": [
            "Do you sell pizza?",
            "What's the weather tomorrow?",
            "Can you fix my car's transmission?",
            "Who won the Super Bowl?",
        ],
    },
    # NuMe Aesthetics — med spa, pricing + about pages.
    uuid.UUID("22222222-2222-2222-2222-222222222226"): {
        "covered": [
            "How much is IV therapy?",
            "What are your hours?",
            "Do you take CareCredit?",
            "How much does Ultherapy cost?",
            "Who is your medical director?",
            "Is the first consultation free?",
        ],
        "not_covered": [
            "Do you do tattoo removal?",
            "Do you offer lip blushing?",
            "Do you have a membership program?",
            "Do you do teeth whitening?",
        ],
        "off_topic": [
            "Can you replace my furnace filter?",
            "What's the capital of France?",
        ],
    },
    # Sunrise Dental — large KB (many service pages).
    uuid.UUID("22222222-2222-2222-2222-222222222228"): {
        "covered": [
            "How does dental implant placement work?",
            "How do you treat gum disease?",
            "What should I do after a tooth extraction?",
            "Do you offer implant-supported dentures?",
            "Where did the dentist go to dental school?",
        ],
        "not_covered": [
            "Do you offer Invisalign?",
            "Do you accept Delta Dental insurance?",
            "Do you see patients on Sundays?",
            "Do you have a payment plan?",
        ],
        "off_topic": [
            "Can you fix my AC?",
            "What's a good pizza place nearby?",
        ],
    },
}


@dataclass(frozen=True)
class Measurement:
    """One question's best match."""

    business_id: uuid.UUID
    category: str  # covered | not_covered | off_topic
    question: str
    top_similarity: float  # 1 - cosine distance, in [-1, 1]


async def _top_similarity(db, business_id: uuid.UUID, embedding: list[float]) -> float:  # noqa: ANN001
    vector = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]"
    row = (
        await db.execute(
            text(
                """
                SELECT MAX(1 - (kc.embedding <=> CAST(:embedding AS vector)))
                FROM knowledge_chunks kc
                JOIN knowledge_sources ks ON kc.source_id = ks.id
                WHERE ks.business_id = :business_id AND kc.embedding IS NOT NULL
                """
            ),
            {"business_id": str(business_id), "embedding": vector},
        )
    ).scalar_one()
    if row is None:
        raise RuntimeError(f"business {business_id} has no embedded knowledge chunks")
    return float(row)


async def measure() -> list[Measurement]:
    """Embed every question and score it against its business's chunks."""
    from app.agents.tools.search_knowledge import _embed
    from app.core.database import AsyncSessionLocal

    measurements = []
    async with AsyncSessionLocal() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        try:
            for business_id, categories in QUESTION_SETS.items():
                for category, questions in categories.items():
                    for question in questions:
                        embedding = await _embed(question)
                        if embedding is None:
                            raise RuntimeError("embedding failed — is OPENAI_API_KEY set?")
                        score = await _top_similarity(db, business_id, embedding)
                        measurements.append(Measurement(business_id, category, question, score))
        finally:
            await db.rollback()
    return measurements


def report(measurements: list[Measurement]) -> str:
    """Per-question scores, per-category spread, and a suggested threshold."""
    lines = []
    for m in sorted(
        measurements, key=lambda m: (str(m.business_id), m.category, -m.top_similarity)
    ):
        lines.append(
            f"{str(m.business_id)[-3:]}  {m.category:12} {m.top_similarity:.3f}  {m.question}"
        )
    lines.append("")
    by_category: dict[str, list[float]] = {}
    for m in measurements:
        by_category.setdefault(m.category, []).append(m.top_similarity)
    for category, scores in by_category.items():
        lines.append(
            f"{category:12} n={len(scores):2}  min={min(scores):.3f}  "
            f"median={statistics.median(scores):.3f}  max={max(scores):.3f}"
        )
    lowest_covered = min(by_category["covered"])
    highest_uncovered = max(by_category["not_covered"] + by_category["off_topic"])
    if lowest_covered > highest_uncovered:
        lines.append(
            f"Separable: suggested threshold = midpoint "
            f"{(lowest_covered + highest_uncovered) / 2:.3f} "
            f"(lowest covered {lowest_covered:.3f}, highest not covered {highest_uncovered:.3f})"
        )
    else:
        lines.append(
            f"NOT separable: lowest covered {lowest_covered:.3f} <= highest not covered "
            f"{highest_uncovered:.3f} — a single threshold will misclassify some questions."
        )
    return "\n".join(lines)


def main() -> int:
    """Measure and print. Returns the exit code."""
    load_dotenv()
    print(report(asyncio.run(measure())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
