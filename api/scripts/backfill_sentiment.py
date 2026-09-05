"""Backfill conversation sentiment for conversations that have never been scored.

Scoring is lazy — it happens when someone opens a conversation
(`GET /conversations/{id}`) — so every thread that predates the feature, or that
nobody has clicked into, shows no sentiment in the inbox list. This walks
existing conversations and scores them once so the list is populated.

Safe to re-run: it uses the same freshness gate as the live path, so an
already-scored, still-fresh conversation costs nothing and makes no LLM call.

Usage (from api/):
    ./.venv/bin/python scripts/backfill_sentiment.py                # all businesses
    ./.venv/bin/python scripts/backfill_sentiment.py --limit 25
    ./.venv/bin/python scripts/backfill_sentiment.py --business-id <uuid>
    ./.venv/bin/python scripts/backfill_sentiment.py --dry-run

Each conversation is one LLM call on `settings.background_model`, so a few
hundred rows is cents — but `--limit` exists so a large table can be done in
batches rather than one long run.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

from sqlalchemy import func, select

sys.path.insert(0, ".")

from app.agents.sentiment import STATE_KEY, ensure_conversation_sentiment  # noqa: E402
from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models import Conversation, Message  # noqa: E402


async def backfill(business_id: UUID | None, limit: int | None, dry_run: bool) -> None:
    """Score unscored conversations, newest first.

    Args:
        business_id: Restrict to one tenant; None means every business.
        limit: Stop after this many conversations. None means no cap.
        dry_run: Report what would be scored without calling the LLM or writing.

    Newest-first ordering means a partial run (interrupted, or `--limit`ed)
    populates the conversations most likely to be looked at first.
    """
    async with AsyncSessionLocal() as db:
        # Only conversations that actually have messages — an empty thread has
        # no transcript to score and would just burn a no-op pass.
        stmt = (
            select(Conversation)
            .join(Message, Message.conversation_id == Conversation.id)
            .group_by(Conversation.id)
            .having(func.count(Message.id) > 0)
            .order_by(Conversation.updated_at.desc())
        )
        if business_id is not None:
            stmt = stmt.where(Conversation.business_id == business_id)
        if limit is not None:
            stmt = stmt.limit(limit)

        conversations = list((await db.execute(stmt)).scalars().all())
        print(f"{len(conversations)} conversation(s) with messages in scope")

        scored = skipped = failed = 0
        for conv in conversations:
            already = (conv.state_json or {}).get(STATE_KEY)
            if dry_run:
                if already:
                    skipped += 1
                else:
                    print(f"  would score {conv.id} ({conv.channel})")
                    scored += 1
                continue

            try:
                await ensure_conversation_sentiment(db, conv)
            except Exception as exc:  # noqa: BLE001 - keep going through the batch
                failed += 1
                print(f"  FAILED {conv.id}: {exc}")
                continue

            result = (conv.state_json or {}).get(STATE_KEY)
            if result and result is not already:
                scored += 1
                print(f"  {conv.id} -> {result['label']} {result['score']}")
            else:
                skipped += 1

        if not dry_run:
            await db.commit()

        verb = "would score" if dry_run else "scored"
        print(f"\n{verb}={scored} skipped(fresh/no-result)={skipped} failed={failed}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--business-id", type=UUID, default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List what would be scored; makes no LLM calls and writes nothing.",
    )
    args = parser.parse_args()
    asyncio.run(backfill(args.business_id, args.limit, args.dry_run))


if __name__ == "__main__":
    main()
