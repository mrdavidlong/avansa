"""search_knowledge tool — cosine-similarity search over knowledge_chunks.

Falls back gracefully when the knowledge base is empty or embeddings are
unavailable (e.g. no OpenAI API key in dev).
"""

from __future__ import annotations

import structlog
from langchain_core.tools import tool
from sqlalchemy import text

from app.agents.context import current_business_id, db_session, serialize_session
from app.agents.tools.tool_logger import write_tool_log

log = structlog.get_logger()

# What to do when the knowledge base can't answer. A bare "the team will follow
# up" is a promise nobody can keep without a number and a record (the
# out_of_knowledge_question eval), so the offer has to be backed by one.
NO_ANSWER_FOLLOW_UP = (
    "Tell the customer you don't have that detail and offer to have the team "
    "follow up. Only promise a follow-up once it is recorded: if they want one, "
    "get their name and best callback number and call handoff_to_human with the "
    "question as the reason (or create_lead if they also want service)."
)


async def _embed(query: str) -> list[float] | None:
    """Return an embedding vector, or None if the OpenAI key is missing."""
    try:
        import os
        from app.core.config import settings
        from openai import AsyncOpenAI

        api_key = settings.openai_api_key or os.getenv("OPENAI_API_KEY")
        if not api_key:
            return None
        client = AsyncOpenAI(api_key=api_key)
        resp = await client.embeddings.create(
            model="text-embedding-3-small",
            input=query,
        )
        return resp.data[0].embedding
    except Exception as exc:
        log.warning("search_knowledge.embed_failed", error=str(exc))
        return None


@tool
@serialize_session
async def search_knowledge(query: str) -> str:
    """Search the business knowledge base for supplemental business-specific information.

    Use this whenever a customer asks about anything specific to this business:
    projects, case studies, past work, FAQs, pricing details, policies, service
    area, team, equipment, warranties, or any other topic that may be documented.
    Use results as supplemental context. Structured service names, service
    durations, service price ranges, and regular business hours from the system
    prompt take precedence if there is any conflict.

    Args:
        query: The search query describing what information is needed.
    """
    db = db_session.get()
    business_id = current_business_id.get()

    embedding = await _embed(query)

    try:
        if embedding is not None:
            # pgvector cosine-distance search. Chunks with embeddings are ranked by
            # similarity; chunks without embeddings (ingested without an API key) are
            # appended at the end so they are never silently dropped.
            vec_str = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]"
            result = await db.execute(
                text("""
                    SELECT kc.content
                    FROM knowledge_chunks kc
                    JOIN knowledge_sources ks ON kc.source_id = ks.id
                    WHERE ks.business_id = :business_id
                    ORDER BY
                        CASE WHEN kc.embedding IS NOT NULL THEN 0 ELSE 1 END,
                        CASE WHEN kc.embedding IS NOT NULL
                             THEN kc.embedding <=> CAST(:embedding AS vector)
                             ELSE NULL END
                    LIMIT 5
                """),
                {"business_id": business_id, "embedding": vec_str},
            )
        else:
            # No embeddings available — return any chunks.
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

        # Both texts tell the model not to fill gaps itself. Top-k search always
        # returns the nearest chunks, relevant or not, and the old empty-result
        # line said "use your general knowledge"; with that, gpt-4o invented a
        # repair warranty the knowledge base never mentions (eval finding F4).
        if not chunks:
            output = (
                "No knowledge base entries found. Answer only from the structured "
                "business details in your instructions (services, prices, hours). "
                "If they don't answer the question, do not guess or make up policies, "
                "warranties, or prices. " + NO_ANSWER_FOLLOW_UP
            )
        else:
            output = (
                "Knowledge base results. Treat these as supplemental context; "
                "structured service names, service durations, service price ranges, "
                "and regular business hours from the system prompt take precedence "
                "if there is any conflict. These are the closest matches, not "
                "necessarily answers: if none of them actually answers the customer's "
                "question, do not guess or make up policies, warranties, or prices. "
                + NO_ANSWER_FOLLOW_UP
                + "\n\n"
                + "\n\n---\n\n".join(chunks)
            )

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
