"""search_knowledge tool — cosine-similarity search over knowledge_chunks.

Falls back gracefully when the knowledge base is empty or embeddings are
unavailable (e.g. no OpenAI API key in dev).
"""

from __future__ import annotations

import structlog
from langchain_core.tools import tool
from sqlalchemy import text

from app.agents.context import current_business_id, db_session
from app.agents.tools.tool_logger import write_tool_log

log = structlog.get_logger()


async def _embed(query: str) -> list[float] | None:
    """Return an embedding vector, or None if the OpenAI key is missing."""
    try:
        from openai import AsyncOpenAI

        client = AsyncOpenAI()
        resp = await client.embeddings.create(
            model="text-embedding-3-small",
            input=query,
        )
        return resp.data[0].embedding
    except Exception as exc:
        log.warning("search_knowledge.embed_failed", error=str(exc))
        return None


@tool
async def search_knowledge(query: str) -> str:
    """Search the business knowledge base for FAQs, pricing details, policies, and service information.

    Use this before answering any factual question about the business, its services,
    pricing, policies, or service area. Returns relevant text excerpts.

    Args:
        query: The search query describing what information is needed.
    """
    db = db_session.get()
    business_id = current_business_id.get()

    embedding = await _embed(query)

    try:
        if embedding is not None:
            # pgvector cosine-distance search.
            vec_str = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]"
            result = await db.execute(
                text("""
                    SELECT kc.content
                    FROM knowledge_chunks kc
                    JOIN knowledge_sources ks ON kc.source_id = ks.id
                    WHERE ks.business_id = :business_id
                      AND kc.embedding IS NOT NULL
                    ORDER BY kc.embedding <=> CAST(:embedding AS vector)
                    LIMIT 5
                """),
                {"business_id": business_id, "embedding": vec_str},
            )
        else:
            # No embeddings available — fall back to returning any chunks.
            result = await db.execute(
                text("""
                    SELECT kc.content
                    FROM knowledge_chunks kc
                    JOIN knowledge_sources ks ON kc.source_id = ks.id
                    WHERE ks.business_id = :business_id
                    LIMIT 5
                """),
                {"business_id": business_id},
            )

        chunks = result.scalars().all()

        if not chunks:
            output = "No knowledge base entries found. Use your general knowledge and the service catalog."
        else:
            output = "\n\n---\n\n".join(chunks)

    except Exception as exc:
        log.warning("search_knowledge.query_failed", error=str(exc))
        output = "Knowledge search is temporarily unavailable."

    await write_tool_log(
        db=db,
        business_id=business_id,
        tool_name="search_knowledge",
        input_data={"query": query},
        output_data={"chunks_found": len(chunks) if "chunks" in dir() else 0},
    )

    return output
