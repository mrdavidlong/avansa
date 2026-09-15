"""Unit and integration tests for the knowledge ingestion service.

Tests cover:
  - _split_text: chunking logic across edge cases
  - _fetch_raw_html / _parse_html: HTML fetching and text extraction via mocked httpx
  - ingest_source: end-to-end (text type, mocked embeddings, no OpenAI key)
  - ingest_source: marks status=failed on error
  - ingest_source: gracefully stores chunks without embeddings when OPENAI_API_KEY unset
"""

from __future__ import annotations

import os
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, KnowledgeChunk, KnowledgeSource
from app.services.knowledge_ingestion import _split_text, ingest_source

pytestmark = pytest.mark.asyncio

BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=BUSINESS_ID,
        name="Test Biz",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    await db.flush()
    return biz


@pytest.fixture
def no_openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the OpenAI key from both places _embed looks for it.

    Clearing os.environ alone isn't enough: settings loads OPENAI_API_KEY from
    api/.env at import, so on a machine with a real key these tests would call
    the live embeddings API and then fail to store the vector in SQLite.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "openai_api_key", None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


async def _make_source(
    db: AsyncSession,
    source_type: str,
    content: str | None = None,
    source_uri: str | None = None,
) -> KnowledgeSource:
    src = KnowledgeSource(
        id=uuid.uuid4(),
        business_id=BUSINESS_ID,
        source_type=source_type,
        name="Test Source",
        status="pending",
        source_uri=source_uri if source_type != "text" else None,
        content=content if source_type == "text" else None,
    )
    db.add(src)
    await db.flush()
    return src


# ── _split_text ───────────────────────────────────────────────────────────────


def test_split_empty_string() -> None:
    assert _split_text("") == []


def test_split_whitespace_only() -> None:
    assert _split_text("   \n\n  ") == []


def test_split_short_text_single_chunk() -> None:
    text = "Hello world"
    chunks = _split_text(text)
    assert len(chunks) == 1
    assert chunks[0] == text


def test_split_long_text_produces_multiple_chunks() -> None:
    # Build a text well over 500 chars
    text = ("A" * 100 + " ") * 10  # 1010 chars
    chunks = _split_text(text)
    assert len(chunks) > 1
    # Every chunk should be non-empty
    assert all(c.strip() for c in chunks)


def test_split_chunks_overlap() -> None:
    """Adjacent chunks share content at the boundary (50-char overlap)."""
    text = "word " * 200  # 1000 chars
    chunks = _split_text(text)
    assert len(chunks) >= 2
    # Last word of chunk[0] should appear at start of chunk[1]
    last_words = chunks[0].split()[-3:]
    first_words = chunks[1].split()[:3]
    assert any(w in first_words for w in last_words)


def test_split_prefers_paragraph_break() -> None:
    """Should break at double newline rather than mid-word."""
    paragraph_a = "A" * 300
    paragraph_b = "B" * 300
    text = paragraph_a + "\n\n" + paragraph_b
    chunks = _split_text(text)
    # Paragraph boundary should be a preferred break point
    # chunk[0] should contain only A's (no B's)
    assert "B" not in chunks[0]


def test_split_prefers_sentence_end() -> None:
    """Should break at '. ' before mid-word."""
    sentence_a = "X" * 400 + ". "
    sentence_b = "Y" * 400
    text = sentence_a + sentence_b
    chunks = _split_text(text)
    # First chunk should end cleanly at the sentence boundary
    assert chunks[0].endswith(".") or chunks[0].endswith(". ")


def test_split_text_shorter_than_overlap_is_single_chunk() -> None:
    """Text shorter than the 50-char overlap must produce exactly one chunk (no tail)."""
    text = "Hello, short text."  # well under 50-char overlap threshold
    chunks = _split_text(text)
    assert len(chunks) == 1
    assert chunks[0] == text


# ── _fetch_raw_html / _parse_html ─────────────────────────────────────────────


async def test_fetch_url_strips_html() -> None:
    from app.services.knowledge_ingestion import _fetch_raw_html, _parse_html

    html = "<html><body><h1>Title</h1><p>Some <b>bold</b> text.</p></body></html>"
    mock_response = MagicMock()
    mock_response.text = html
    mock_response.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=mock_response)

    with patch("app.services.knowledge_ingestion.httpx.AsyncClient", return_value=mock_client):
        raw_html = await _fetch_raw_html("https://example.com")

    _title, result = _parse_html(raw_html)
    assert "Title" in result
    assert "bold" in result
    # HTML tags should be stripped
    assert "<h1>" not in result
    assert "<b>" not in result


async def test_fetch_url_http_error_propagates() -> None:
    """An HTTP error from the server should raise, not silently fail."""
    import httpx
    from app.services.knowledge_ingestion import _fetch_raw_html

    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock(side_effect=httpx.HTTPStatusError(
        "404", request=MagicMock(), response=MagicMock()
    ))

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=mock_response)

    with patch("app.services.knowledge_ingestion.httpx.AsyncClient", return_value=mock_client):
        with pytest.raises(Exception):
            await _fetch_raw_html("https://example.com/notfound")


# ── ingest_source: text type ───────────────────────────────────────────────────


async def test_ingest_text_source_no_openai_key(
    db: AsyncSession, seed_business: Business, no_openai_key: None
) -> None:
    """Ingestion without OPENAI_API_KEY stores chunks with embedding=None and marks indexed."""
    src = await _make_source(db, "text", content="We are open Mon–Fri 8am–6pm. Emergency service available.")

    await ingest_source(src.id, db)

    await db.refresh(src)
    assert src.status == "indexed"

    chunks = (
        await db.execute(select(KnowledgeChunk).where(KnowledgeChunk.source_id == src.id))
    ).scalars().all()
    assert len(chunks) >= 1
    assert all(c.embedding is None for c in chunks)
    assert all(c.content for c in chunks)


async def test_ingest_text_source_with_mocked_embeddings(
    db: AsyncSession, seed_business: Business
) -> None:
    """Ingestion calls _embed and marks source indexed.

    SQLite can't store list vectors, so we mock _embed to return [] — this
    verifies the ingestion flow runs end-to-end without hitting the SQLite
    type limitation on the Vector(Text) column.
    """
    src = await _make_source(db, "text", content="Emergency HVAC service available 24/7.")

    with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
        with patch("app.services.knowledge_ingestion._embed", new=AsyncMock(return_value=[])):
            await ingest_source(src.id, db)

    await db.refresh(src)
    assert src.status == "indexed"

    chunks = (
        await db.execute(select(KnowledgeChunk).where(KnowledgeChunk.source_id == src.id))
    ).scalars().all()
    assert len(chunks) >= 1


async def test_ingest_nonexistent_source_is_noop(db: AsyncSession) -> None:
    """ingest_source with an unknown ID should return without error."""
    await ingest_source(uuid.uuid4(), db)  # Should not raise


async def test_ingest_marks_failed_on_error(
    db: AsyncSession, seed_business: Business
) -> None:
    """If embedding raises, the source status must be set to 'failed'."""
    src = await _make_source(db, "text", content="Some content to embed.")

    with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
        with patch(
            "app.services.knowledge_ingestion._embed",
            new=AsyncMock(side_effect=RuntimeError("OpenAI is down")),
        ):
            with pytest.raises(RuntimeError):
                await ingest_source(src.id, db)

    await db.refresh(src)
    assert src.status == "failed"


# ── ingest_source: url type ────────────────────────────────────────────────────


async def test_ingest_url_source(
    db: AsyncSession, seed_business: Business, no_openai_key: None
) -> None:
    """URL source should fetch, chunk, store content column, and mark indexed."""
    src = await _make_source(db, "url", source_uri="https://example.com")

    fetched_html = "<html><body><p>" + "We offer HVAC services in Bellevue and Kirkland. " * 5 + "</p></body></html>"

    with patch("app.services.knowledge_ingestion._fetch_raw_html", new=AsyncMock(return_value=fetched_html)):
        await ingest_source(src.id, db)

    await db.refresh(src)
    assert src.status == "indexed"
    # content column should be populated with fetched text
    assert src.content is not None
    assert "HVAC" in src.content

    chunks = (
        await db.execute(select(KnowledgeChunk).where(KnowledgeChunk.source_id == src.id))
    ).scalars().all()
    assert len(chunks) >= 1
    assert "HVAC" in chunks[0].content


# ── ingest_source: empty content edge case ────────────────────────────────────


async def test_ingest_empty_text_produces_no_chunks(
    db: AsyncSession, seed_business: Business, no_openai_key: None
) -> None:
    """An empty text source should index to zero chunks but still mark indexed."""
    src = await _make_source(db, "text", content="")

    await ingest_source(src.id, db)

    await db.refresh(src)
    assert src.status == "indexed"

    chunks = (
        await db.execute(select(KnowledgeChunk).where(KnowledgeChunk.source_id == src.id))
    ).scalars().all()
    assert len(chunks) == 0


# ── _parse_html ────────────────────────────────────────────────────────────────


def test_parse_html_extracts_title_and_text() -> None:
    from app.services.knowledge_ingestion import _parse_html
    html = "<html><head><title>My Page</title></head><body><p>Hello world.</p></body></html>"
    title, text = _parse_html(html)
    assert title == "My Page"
    assert "Hello world" in text


def test_parse_html_empty_returns_empty() -> None:
    from app.services.knowledge_ingestion import _parse_html
    title, text = _parse_html("")
    assert title == ""
    # text may be empty or whitespace
    assert text.strip() == ""


# ── discover_pages ─────────────────────────────────────────────────────────────


async def test_discover_pages_exact_returns_one_page() -> None:
    from app.services.knowledge_ingestion import _discover_pages

    html = "<html><head><title>Home</title></head><body><a href='/about'>About</a><p>HVAC text.</p></body></html>"
    mock_response = MagicMock()
    mock_response.text = html
    mock_response.headers = {"content-type": "text/html"}
    mock_response.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(return_value=mock_response)

    with patch("app.services.knowledge_ingestion.httpx.AsyncClient", return_value=mock_client):
        pages = await _discover_pages("https://example.com/", "exact", 10)

    assert len(pages) == 1
    url, title, text = pages[0]
    assert url == "https://example.com/"
    assert "HVAC" in text


async def test_discover_pages_uses_sitemap_when_available() -> None:
    """When a sitemap is present, domain-mode discovery uses it instead of HTML BFS."""
    from app.services.knowledge_ingestion import _discover_pages

    sitemap_xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/</loc></url>
  <url><loc>https://example.com/services</loc></url>
  <url><loc>https://example.com/about</loc></url>
</urlset>"""

    page_html = "<html><head><title>Page</title></head><body><p>HVAC content here.</p></body></html>"

    robots_resp = MagicMock()
    robots_resp.status_code = 404
    robots_resp.raise_for_status = MagicMock()

    sitemap_resp = MagicMock()
    sitemap_resp.status_code = 200
    sitemap_resp.text = sitemap_xml
    sitemap_resp.headers = {"content-type": "application/xml"}
    sitemap_resp.raise_for_status = MagicMock()

    page_resp = MagicMock()
    page_resp.status_code = 200
    page_resp.text = page_html
    page_resp.headers = {"content-type": "text/html"}
    page_resp.raise_for_status = MagicMock()

    def _make_get(url, **kwargs):
        if "robots" in url:
            return robots_resp
        if "sitemap" in url:
            return sitemap_resp
        return page_resp

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.get = AsyncMock(side_effect=_make_get)

    with patch("app.services.knowledge_ingestion.httpx.AsyncClient", return_value=mock_client):
        pages = await _discover_pages("https://example.com/", "domain", 20)

    urls = [p[0] for p in pages]
    assert "https://example.com/" in urls
    assert "https://example.com/services" in urls
    assert "https://example.com/about" in urls
