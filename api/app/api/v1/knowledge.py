"""Knowledge source endpoints.

Owners manage the knowledge base their AI uses to answer questions.
Three source types, all via multipart/form-data:
  text — paste content directly; stored in the `content` column
  url  — a URL to crawl; stored in `source_uri`, fetched at ingest time
  pdf  — file upload; text extracted immediately, stored in `content`;
         original filename stored in `source_uri` for display only

Crawl modes (url type only, set at creation time):
  exact  — index just this one URL (default)
  path   — BFS-crawl all pages sharing the seed URL's path prefix
  domain — BFS-crawl all pages in the seed URL's domain

For path/domain: POST creates a placeholder source (status="crawling"),
fires crawl_and_create_sources as a background task, which creates one
KnowledgeSource per discovered page, then deletes the placeholder.

Discovery endpoints (Milestone 2):
  POST /knowledge/discover     — BFS-discover URLs without creating sources
  POST /knowledge/crawl-batch  — create+index a user-selected list of URLs

Ingestion is async: API returns immediately (status="pending" or "crawling").
Poll GET /knowledge/{id} every few seconds until status is "indexed" or "failed".
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import KnowledgeChunk, KnowledgeSource
from app.schemas import CrawlBatchItem, DiscoveredUrl, KnowledgeSourceRead
from app.services.knowledge_ingestion import (
    crawl_and_create_sources,
    discover_pages,
    extract_pdf_bytes,
    ingest_source,
)

router = APIRouter()


async def _with_chunk_count(source: KnowledgeSource, db: AsyncSession) -> KnowledgeSourceRead:
    """Build a KnowledgeSourceRead, populating chunk_count from the DB."""
    count_result = await db.execute(
        select(func.count()).where(KnowledgeChunk.source_id == source.id)
    )
    chunk_count = count_result.scalar() or 0
    data = KnowledgeSourceRead.model_validate(source)
    data.chunk_count = chunk_count
    return data


@router.get("", response_model=list[KnowledgeSourceRead])
async def list_knowledge_sources(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[KnowledgeSourceRead]:
    result = await db.execute(
        select(KnowledgeSource)
        .where(KnowledgeSource.business_id == user.business_id)
        .order_by(KnowledgeSource.created_at.desc())
    )
    sources = result.scalars().all()

    if sources:
        counts_result = await db.execute(
            select(KnowledgeChunk.source_id, func.count().label("n"))
            .where(KnowledgeChunk.source_id.in_([s.id for s in sources]))
            .group_by(KnowledgeChunk.source_id)
        )
        counts = {row.source_id: row.n for row in counts_result}
    else:
        counts = {}

    output = []
    for source in sources:
        item = KnowledgeSourceRead.model_validate(source)
        item.chunk_count = counts.get(source.id, 0)
        output.append(item)
    return output


@router.post("/discover", response_model=list[DiscoveredUrl])
async def discover_knowledge_urls(
    source_uri: Annotated[str, Body(embed=True)],
    crawl_mode: Annotated[str, Body(embed=True)] = "path",
    crawl_limit: Annotated[int, Body(embed=True)] = 10,
    user: AuthUser = Depends(get_current_user),
) -> list[DiscoveredUrl]:
    """Discover URLs without creating any sources. Used for the preview step."""
    if crawl_mode not in ("exact", "path", "domain"):
        raise HTTPException(status_code=422, detail="crawl_mode must be exact, path, or domain")
    if crawl_limit < 1 or crawl_limit > 100:
        raise HTTPException(status_code=422, detail="crawl_limit must be 1-100")

    pages = await discover_pages(source_uri, crawl_mode, crawl_limit)
    return [DiscoveredUrl(**p) for p in pages]


@router.post("/crawl-batch", response_model=list[KnowledgeSourceRead], status_code=status.HTTP_201_CREATED)
async def crawl_batch(
    items: list[CrawlBatchItem],
    background_tasks: BackgroundTasks,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[KnowledgeSourceRead]:
    """Create one KnowledgeSource per selected URL and kick off indexing for each."""
    sources = []
    for item in items:
        source = KnowledgeSource(
            business_id=user.business_id,
            source_type="url",
            name=item.name,
            source_uri=item.url,
            status="pending",
            crawl_mode="exact",
        )
        db.add(source)
        sources.append(source)

    await db.commit()
    for source in sources:
        await db.refresh(source)

    for source in sources:
        background_tasks.add_task(_run_ingest, source.id)

    return [KnowledgeSourceRead.model_validate(s) for s in sources]


@router.post("", response_model=KnowledgeSourceRead, status_code=status.HTTP_201_CREATED)
async def create_knowledge_source(
    source_type: Annotated[str, Form()],
    name: Annotated[str, Form()],
    background_tasks: BackgroundTasks,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    source_uri: Annotated[str | None, Form()] = None,
    content: Annotated[str | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    crawl_mode: Annotated[str, Form()] = "exact",
    crawl_limit: Annotated[int | None, Form()] = None,
) -> KnowledgeSourceRead:
    if source_type not in ("text", "url", "pdf"):
        raise HTTPException(status_code=422, detail="source_type must be text, url, or pdf")
    if source_type == "url" and not source_uri:
        raise HTTPException(status_code=422, detail="source_uri required for url type")
    if source_type == "text" and not content:
        raise HTTPException(status_code=422, detail="content required for text type")
    if source_type == "pdf" and not file:
        raise HTTPException(status_code=422, detail="file required for pdf type")
    if crawl_mode not in ("exact", "path", "domain"):
        raise HTTPException(status_code=422, detail="crawl_mode must be exact, path, or domain")

    stored_content = content
    stored_uri = source_uri if source_type == "url" else None
    initial_status = "pending"

    if source_type == "pdf" and file:
        pdf_bytes = await file.read()
        stored_content = extract_pdf_bytes(pdf_bytes)
        stored_uri = file.filename

    if source_type == "url" and crawl_mode in ("path", "domain"):
        initial_status = "crawling"

    source = KnowledgeSource(
        business_id=user.business_id,
        source_type=source_type,
        name=name,
        source_uri=stored_uri,
        content=stored_content,
        status=initial_status,
        crawl_mode=crawl_mode,
        crawl_limit=crawl_limit,
    )
    db.add(source)
    await db.commit()
    await db.refresh(source)

    if crawl_mode in ("path", "domain"):
        background_tasks.add_task(crawl_and_create_sources, source.id)
    else:
        background_tasks.add_task(_run_ingest, source.id)

    return KnowledgeSourceRead.model_validate(source)


@router.get("/{source_id}", response_model=KnowledgeSourceRead)
async def get_knowledge_source(
    source_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> KnowledgeSourceRead:
    source = await db.get(KnowledgeSource, source_id)
    if source is None or source.business_id != user.business_id:
        raise HTTPException(status_code=404, detail="Not found")
    return await _with_chunk_count(source, db)


@router.patch("/{source_id}", response_model=KnowledgeSourceRead)
async def update_knowledge_source(
    source_id: UUID,
    background_tasks: BackgroundTasks,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    name: Annotated[str | None, Form()] = None,
    content: Annotated[str | None, Form()] = None,
    source_uri: Annotated[str | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
) -> KnowledgeSourceRead:
    source = await db.get(KnowledgeSource, source_id)
    if source is None or source.business_id != user.business_id:
        raise HTTPException(status_code=404, detail="Not found")

    if name is not None:
        source.name = name

    content_changed = False
    if source.source_type == "text" and content is not None:
        source.content = content
        content_changed = True
    elif source.source_type == "url" and content is not None:
        # User edited the crawled text directly
        source.content = content
        content_changed = True
    elif source.source_type == "url" and source_uri is not None:
        # Re-crawl: update URL + clear cached content so it re-fetches
        source.source_uri = source_uri
        source.content = None
        content_changed = True
    elif source.source_type == "pdf" and file is not None:
        source.content = extract_pdf_bytes(await file.read())
        source.source_uri = file.filename
        content_changed = True

    if not content_changed:
        # Name-only save: no re-indexing needed
        await db.commit()
        return await _with_chunk_count(source, db)

    # Content changed: clear existing chunks and re-index
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.source_id == source.id))
    source.status = "pending"
    await db.commit()

    background_tasks.add_task(_run_ingest, source.id)
    return await _with_chunk_count(source, db)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_knowledge_source(
    source_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    source = await db.get(KnowledgeSource, source_id)
    if source is None or source.business_id != user.business_id:
        raise HTTPException(status_code=404, detail="Not found")
    # Cascade delete removes knowledge_chunks (and their embeddings) automatically
    await db.delete(source)
    await db.commit()


async def _run_ingest(source_id: UUID) -> None:
    """Run ingestion in a fresh DB session (called as a BackgroundTask)."""
    from app.core.database import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        async with db.begin():
            await ingest_source(source_id, db)
