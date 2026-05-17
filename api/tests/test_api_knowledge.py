"""Endpoint tests for /api/v1/knowledge.

Tests use the in-memory SQLite fixture from conftest.py.
The ingestion BackgroundTask is patched out — service-layer ingestion
logic is tested separately in test_knowledge_ingestion.py.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Business, KnowledgeChunk, KnowledgeSource

BUSINESS_ID = "22222222-2222-2222-2222-222222222222"
OTHER_BUSINESS_ID = "22222222-2222-2222-2222-222222222299"

pytestmark = pytest.mark.asyncio


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.UUID(BUSINESS_ID),
        name="Test Biz",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    await db.flush()
    return biz


@pytest_asyncio.fixture
async def seed_other_business(db: AsyncSession) -> Business:
    """A second business — used for isolation tests."""
    biz = Business(
        id=uuid.UUID(OTHER_BUSINESS_ID),
        name="Other Biz",
        timezone="America/Los_Angeles",
        vertical="law_firm",
        plan="pilot",
    )
    db.add(biz)
    await db.flush()
    return biz


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest_asyncio.fixture
async def seed_source(db: AsyncSession, seed_business: Business) -> KnowledgeSource:
    src = KnowledgeSource(
        id=uuid.uuid4(),
        business_id=uuid.UUID(BUSINESS_ID),
        source_type="text",
        name="Test FAQ",
        status="indexed",
        source_uri=None,
        content="Q: Do you offer emergency service? A: Yes, with a $150 surcharge.",
    )
    db.add(src)
    chunk = KnowledgeChunk(
        id=uuid.uuid4(),
        source_id=src.id,
        content="Q: Do you offer emergency service? A: Yes, with a $150 surcharge.",
        embedding=None,
        metadata_json={},
    )
    db.add(chunk)
    await db.flush()
    return src


# ── GET /knowledge ─────────────────────────────────────────────────────────────


async def test_list_empty(client: AsyncClient, seed_business: Business) -> None:
    resp = await client.get("/api/v1/knowledge")
    assert resp.status_code == 200
    assert resp.json() == []


async def test_list_returns_sources(
    client: AsyncClient, seed_source: KnowledgeSource
) -> None:
    resp = await client.get("/api/v1/knowledge")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["name"] == "Test FAQ"
    assert data[0]["source_type"] == "text"
    assert data[0]["status"] == "indexed"
    assert data[0]["chunk_count"] == 1


async def test_list_does_not_leak_other_business(
    client: AsyncClient,
    seed_source: KnowledgeSource,
    seed_other_business: Business,
    db: AsyncSession,
) -> None:
    """Sources from another business must not appear in the list."""
    other_src = KnowledgeSource(
        id=uuid.uuid4(),
        business_id=uuid.UUID(OTHER_BUSINESS_ID),
        source_type="text",
        name="Other FAQ",
        status="indexed",
        source_uri=None,
        content="Other business content",
    )
    db.add(other_src)
    await db.flush()

    resp = await client.get("/api/v1/knowledge")
    assert resp.status_code == 200
    names = [s["name"] for s in resp.json()]
    assert "Test FAQ" in names
    assert "Other FAQ" not in names


# ── POST /knowledge (multipart/form-data) ──────────────────────────────────────


async def test_create_text_source(
    client: AsyncClient, seed_business: Business
) -> None:
    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        resp = await client.post(
            "/api/v1/knowledge",
            data={"source_type": "text", "name": "My FAQ", "content": "We are open Mon-Fri."},
        )
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "My FAQ"
    assert data["source_type"] == "text"
    assert data["status"] == "pending"
    assert "id" in data


async def test_create_url_source(
    client: AsyncClient, seed_business: Business
) -> None:
    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        resp = await client.post(
            "/api/v1/knowledge",
            data={"source_type": "url", "name": "Services Page", "source_uri": "https://example.com/services"},
        )
    assert resp.status_code == 201
    data = resp.json()
    assert data["source_type"] == "url"
    assert data["status"] == "pending"


async def test_create_pdf_source(
    client: AsyncClient, seed_business: Business
) -> None:
    """PDF upload: file bytes are sent as multipart, text extracted at upload time."""
    import io
    fake_pdf_text = "Service pricing for 2026."

    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        with patch("app.api.v1.knowledge.extract_pdf_bytes", return_value=fake_pdf_text):
            resp = await client.post(
                "/api/v1/knowledge",
                data={"source_type": "pdf", "name": "Pricing PDF"},
                files={"file": ("pricing.pdf", io.BytesIO(b"%PDF-fake"), "application/pdf")},
            )
    assert resp.status_code == 201
    data = resp.json()
    assert data["source_type"] == "pdf"
    assert data["status"] == "pending"
    assert data["source_uri"] == "pricing.pdf"  # original filename stored for display


async def test_create_requires_name(
    client: AsyncClient, seed_business: Business
) -> None:
    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        resp = await client.post(
            "/api/v1/knowledge",
            data={"source_type": "text", "content": "Some content"},
        )
    assert resp.status_code == 422


async def test_create_invalid_source_type(
    client: AsyncClient, seed_business: Business
) -> None:
    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        resp = await client.post(
            "/api/v1/knowledge",
            data={"source_type": "csv", "name": "Bad type", "content": "data"},
        )
    assert resp.status_code == 422


# ── GET /knowledge/{id} ────────────────────────────────────────────────────────


async def test_get_source(client: AsyncClient, seed_source: KnowledgeSource) -> None:
    resp = await client.get(f"/api/v1/knowledge/{seed_source.id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == str(seed_source.id)
    assert data["chunk_count"] == 1


async def test_get_nonexistent_returns_404(
    client: AsyncClient, seed_business: Business
) -> None:
    resp = await client.get(f"/api/v1/knowledge/{uuid.uuid4()}")
    assert resp.status_code == 404


async def test_get_other_business_source_returns_404(
    client: AsyncClient,
    seed_other_business: Business,
    db: AsyncSession,
) -> None:
    """Cannot retrieve a source that belongs to a different business."""
    other_src = KnowledgeSource(
        id=uuid.uuid4(),
        business_id=uuid.UUID(OTHER_BUSINESS_ID),
        source_type="text",
        name="Private",
        status="indexed",
        source_uri=None,
        content="Confidential content",
    )
    db.add(other_src)
    await db.flush()

    resp = await client.get(f"/api/v1/knowledge/{other_src.id}")
    assert resp.status_code == 404


# ── DELETE /knowledge/{id} ─────────────────────────────────────────────────────


async def test_delete_source(
    client: AsyncClient, seed_source: KnowledgeSource, db: AsyncSession
) -> None:
    resp = await client.delete(f"/api/v1/knowledge/{seed_source.id}")
    assert resp.status_code == 204

    # Verify gone from DB
    gone = await db.get(KnowledgeSource, seed_source.id)
    assert gone is None


async def test_delete_cascades_chunks(
    client: AsyncClient, seed_source: KnowledgeSource, db: AsyncSession
) -> None:
    """Deleting a source must also delete its chunks."""
    from sqlalchemy import select
    chunks_before = (
        await db.execute(
            select(KnowledgeChunk).where(KnowledgeChunk.source_id == seed_source.id)
        )
    ).scalars().all()
    assert len(chunks_before) == 1

    await client.delete(f"/api/v1/knowledge/{seed_source.id}")

    chunks_after = (
        await db.execute(
            select(KnowledgeChunk).where(KnowledgeChunk.source_id == seed_source.id)
        )
    ).scalars().all()
    assert len(chunks_after) == 0


async def test_delete_nonexistent_returns_404(
    client: AsyncClient, seed_business: Business
) -> None:
    resp = await client.delete(f"/api/v1/knowledge/{uuid.uuid4()}")
    assert resp.status_code == 404


async def test_delete_other_business_source_returns_404(
    client: AsyncClient,
    seed_other_business: Business,
    db: AsyncSession,
) -> None:
    other_src = KnowledgeSource(
        id=uuid.uuid4(),
        business_id=uuid.UUID(OTHER_BUSINESS_ID),
        source_type="text",
        name="Private",
        status="indexed",
        source_uri=None,
        content="Content",
    )
    db.add(other_src)
    await db.flush()

    resp = await client.delete(f"/api/v1/knowledge/{other_src.id}")
    assert resp.status_code == 404


# ── PATCH /knowledge/{id} — Milestone 0 ───────────────────────────────────────


@pytest_asyncio.fixture
async def seed_url_source(db: AsyncSession, seed_business: Business) -> KnowledgeSource:
    src = KnowledgeSource(
        id=uuid.uuid4(),
        business_id=uuid.UUID(BUSINESS_ID),
        source_type="url",
        name="Services Page",
        status="indexed",
        source_uri="https://example.com/services",
        content="We offer HVAC repair and installation.",
    )
    db.add(src)
    chunk = KnowledgeChunk(
        id=uuid.uuid4(),
        source_id=src.id,
        content="We offer HVAC repair and installation.",
        embedding=None,
        metadata_json={},
    )
    db.add(chunk)
    await db.flush()
    return src


async def test_patch_name_only_does_not_reindex(
    client: AsyncClient, seed_source: KnowledgeSource, db: AsyncSession
) -> None:
    """PATCH with only name must not clear chunks or change status to pending."""
    from sqlalchemy import select as sa_select
    chunks_before = (
        await db.execute(sa_select(KnowledgeChunk).where(KnowledgeChunk.source_id == seed_source.id))
    ).scalars().all()
    assert len(chunks_before) == 1

    resp = await client.patch(
        f"/api/v1/knowledge/{seed_source.id}",
        data={"name": "Updated Name"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["name"] == "Updated Name"
    assert data["status"] == "indexed"
    assert data["chunk_count"] == 1


async def test_patch_content_does_reindex(
    client: AsyncClient, seed_source: KnowledgeSource, db: AsyncSession
) -> None:
    """PATCH with new content must clear chunks and set status=pending."""
    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        resp = await client.patch(
            f"/api/v1/knowledge/{seed_source.id}",
            data={"content": "Completely new FAQ content here."},
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "pending"
    assert data["chunk_count"] == 0


async def test_patch_url_source_name_only_stays_indexed(
    client: AsyncClient, seed_url_source: KnowledgeSource, db: AsyncSession
) -> None:
    """PATCH with only name on URL source must not re-crawl or change status."""
    resp = await client.patch(
        f"/api/v1/knowledge/{seed_url_source.id}",
        data={"name": "Renamed URL Source"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["name"] == "Renamed URL Source"
    assert data["status"] == "indexed"


async def test_patch_url_recrawl_sets_pending(
    client: AsyncClient, seed_url_source: KnowledgeSource, db: AsyncSession
) -> None:
    """PATCH with source_uri on URL source must trigger re-crawl (status=pending)."""
    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        resp = await client.patch(
            f"/api/v1/knowledge/{seed_url_source.id}",
            data={"source_uri": "https://example.com/services"},
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "pending"


# ── POST /knowledge — crawl_mode (Milestone 1) ─────────────────────────────────


async def test_create_url_exact_mode(
    client: AsyncClient, seed_business: Business
) -> None:
    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        resp = await client.post(
            "/api/v1/knowledge",
            data={"source_type": "url", "name": "Home", "source_uri": "https://example.com", "crawl_mode": "exact"},
        )
    assert resp.status_code == 201
    data = resp.json()
    assert data["status"] == "pending"
    assert data["crawl_mode"] == "exact"


async def test_create_url_path_mode_creates_crawling_source(
    client: AsyncClient, seed_business: Business
) -> None:
    with patch("app.api.v1.knowledge.crawl_and_create_sources", new_callable=AsyncMock):
        resp = await client.post(
            "/api/v1/knowledge",
            data={"source_type": "url", "name": "Site pages", "source_uri": "https://example.com/", "crawl_mode": "path", "crawl_limit": "5"},
        )
    assert resp.status_code == 201
    data = resp.json()
    assert data["status"] == "crawling"
    assert data["crawl_mode"] == "path"
    assert data["crawl_limit"] == 5


# ── POST /knowledge/discover (Milestone 2) ─────────────────────────────────────


async def test_discover_returns_url_list(
    client: AsyncClient, seed_business: Business
) -> None:
    mock_pages = [{"url": "https://example.com/", "title": "Home"}]
    with patch("app.api.v1.knowledge.discover_pages", new_callable=AsyncMock, return_value=mock_pages):
        resp = await client.post(
            "/api/v1/knowledge/discover",
            json={"source_uri": "https://example.com/", "crawl_mode": "path", "crawl_limit": 10},
        )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["url"] == "https://example.com/"
    assert data[0]["title"] == "Home"


async def test_discover_invalid_crawl_mode_returns_422(
    client: AsyncClient, seed_business: Business
) -> None:
    resp = await client.post(
        "/api/v1/knowledge/discover",
        json={"source_uri": "https://example.com/", "crawl_mode": "invalid", "crawl_limit": 10},
    )
    assert resp.status_code == 422


# ── POST /knowledge/crawl-batch (Milestone 2) ──────────────────────────────────


async def test_crawl_batch_creates_sources(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    items = [
        {"url": "https://example.com/", "name": "Home"},
        {"url": "https://example.com/services", "name": "Services"},
    ]
    with patch("app.api.v1.knowledge._run_ingest", new_callable=AsyncMock):
        resp = await client.post("/api/v1/knowledge/crawl-batch", json=items)
    assert resp.status_code == 201
    data = resp.json()
    assert len(data) == 2
    names = {s["name"] for s in data}
    assert names == {"Home", "Services"}
    assert all(s["status"] == "pending" for s in data)
    assert all(s["source_type"] == "url" for s in data)


async def test_crawl_batch_empty_returns_empty_list(
    client: AsyncClient, seed_business: Business
) -> None:
    resp = await client.post("/api/v1/knowledge/crawl-batch", json=[])
    assert resp.status_code == 201
    assert resp.json() == []
