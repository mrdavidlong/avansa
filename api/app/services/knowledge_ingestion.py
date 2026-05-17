"""Ingest a KnowledgeSource into searchable chunks with pgvector embeddings.

Source types:
  url  — source_uri holds the URL; text is fetched at ingest time via httpx + html2text
          and stored back in content so the UI can display/edit it
  text — content column holds raw text; source_uri is NULL
  pdf  — content column holds text extracted at upload time; source_uri holds original filename

Crawl modes (url type only):
  exact  — single URL (default)
  path   — BFS all pages whose path starts with the seed URL's path
  domain — BFS all pages in the seed URL's domain

For path/domain, `crawl_and_create_sources` is called as a BackgroundTask on the
seed source (status="crawling"). It creates one KnowledgeSource per discovered page,
ingests each, then deletes the seed.

Chunks are ~500 characters with 50-char overlap, embedded using
OpenAI text-embedding-3-small (1536 dims, matches the Vector column).

If OPENAI_API_KEY is unset (local dev without key), chunks are stored
without embeddings so the source is still marked "indexed" and the UI
works — vector search degrades gracefully per search_knowledge.py.
"""

from __future__ import annotations

import os
from collections import deque
from urllib.parse import urljoin, urlparse
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeChunk, KnowledgeSource

_CHUNK_SIZE = 500
_CHUNK_OVERLAP = 50
_EMBED_MODEL = "text-embedding-3-small"
_DEFAULT_HEADERS = {"User-Agent": "Avansa/1.0 (knowledge indexer)"}
_DEFAULT_LIMIT_PATH = 10
_DEFAULT_LIMIT_DOMAIN = 20


async def ingest_source(source_id: UUID, db: AsyncSession) -> None:
    source = await db.get(KnowledgeSource, source_id)
    if source is None:
        return

    try:
        text = await _extract_text(source)

        # Store fetched text so the UI can display and edit it
        if source.source_type == "url" and not source.content:
            source.content = text

        chunks = _split_text(text)
        vectors = await _embed(chunks)

        for i, content in enumerate(chunks):
            db.add(KnowledgeChunk(
                source_id=source.id,
                content=content,
                embedding=vectors[i] if vectors else None,
                metadata_json={},
            ))

        source.status = "indexed"
        await db.commit()
    except Exception:
        source.status = "failed"
        await db.commit()
        raise


async def crawl_and_create_sources(seed_id: UUID) -> None:
    """BFS-crawl pages based on seed source's crawl_mode, create one source per page.

    Called as a BackgroundTask. The seed source (status="crawling") is deleted
    after all pages are created and indexed.
    """
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        seed = await db.get(KnowledgeSource, seed_id)
        if seed is None:
            return

        seed_url = seed.source_uri or ""
        mode = seed.crawl_mode
        limit = seed.crawl_limit
        if limit is None:
            limit = _DEFAULT_LIMIT_PATH if mode == "path" else _DEFAULT_LIMIT_DOMAIN
        business_id = seed.business_id

    pages = await _discover_pages(seed_url, mode, limit)

    async with AsyncSessionLocal() as db:
        async with db.begin():
            for url, title, text in pages:
                source = KnowledgeSource(
                    business_id=business_id,
                    source_type="url",
                    name=title or url,
                    source_uri=url,
                    content=text,
                    status="pending",
                    crawl_mode="exact",
                )
                db.add(source)
            # Delete the seed placeholder now that pages are being created
            seed = await db.get(KnowledgeSource, seed_id)
            if seed is not None:
                await db.delete(seed)

    # Ingest each newly created page in its own session
    async with AsyncSessionLocal() as db:
        from sqlalchemy import select
        result = await db.execute(
            select(KnowledgeSource)
            .where(
                KnowledgeSource.business_id == business_id,
                KnowledgeSource.source_uri.in_([url for url, _, _ in pages]),
                KnowledgeSource.status == "pending",
            )
        )
        new_sources = result.scalars().all()

    for source in new_sources:
        async with AsyncSessionLocal() as db:
            async with db.begin():
                await ingest_source(source.id, db)


async def discover_pages(seed_url: str, mode: str, limit: int) -> list[dict[str, str]]:
    """Public interface for the /discover endpoint.

    Returns a list of {url, title} dicts without creating any database rows.
    """
    pages = await _discover_pages(seed_url, mode, limit)
    return [{"url": url, "title": title or url} for url, title, _ in pages]


async def _discover_pages(seed_url: str, mode: str, limit: int) -> list[tuple[str, str, str]]:
    """Discover pages matching mode, up to limit. Returns (url, title, text) tuples.

    Strategy (in priority order):
    1. Sitemap-first: try GET /sitemap.xml from the domain. Parse it (handles both
       <urlset> and <sitemapindex> with one level of recursion). Filter URLs by mode.
       If sitemap yields ≥ 1 matching URL, use it as the canonical page list.
    2. HTML BFS fallback: if no sitemap is found or parseable, BFS-crawl <a href>
       links from the seed page. This covers custom/static sites without sitemaps.

    For `exact` mode, skip discovery entirely — just fetch the one URL.
    For `path` mode, keep only URLs whose path starts with the seed URL's path prefix.
    For `domain` mode, keep all URLs whose netloc matches the seed domain.
    """
    parsed_seed = urlparse(seed_url)
    seed_domain = parsed_seed.netloc
    seed_path_prefix = parsed_seed.path.rstrip("/") or "/"

    if mode == "exact":
        async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
            try:
                r = await client.get(seed_url, headers=_DEFAULT_HEADERS)
                r.raise_for_status()
                title, text = _parse_html(r.text)
                return [(seed_url, title, text)] if text.strip() else []
            except Exception:
                return []

    def _url_matches(url: str) -> bool:
        p = urlparse(url)
        if p.netloc != seed_domain:
            return False
        if mode == "path":
            return p.path.startswith(seed_path_prefix)
        return True  # domain mode

    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        # ── Strategy 1: sitemap ───────────────────────────────────────────────
        sitemap_urls = await _fetch_sitemap_urls(seed_domain, client)
        filtered = [u for u in sitemap_urls if _url_matches(u)]

        if filtered:
            # Sitemap found — fetch content for each matching URL up to limit
            results: list[tuple[str, str, str]] = []
            for url in filtered[:limit]:
                try:
                    r = await client.get(url, headers=_DEFAULT_HEADERS)
                    r.raise_for_status()
                    if "text/html" not in r.headers.get("content-type", ""):
                        continue
                    title, text = _parse_html(r.text)
                    if text.strip():
                        results.append((url, title, text))
                except Exception:
                    continue
            return results

        # ── Strategy 2: HTML BFS fallback ────────────────────────────────────
        visited: set[str] = set()
        queue: deque[str] = deque([seed_url])
        results = []

        while queue and len(results) < limit:
            url = queue.popleft()
            if url in visited:
                continue
            visited.add(url)

            try:
                r = await client.get(url, headers=_DEFAULT_HEADERS)
                r.raise_for_status()
            except Exception:
                continue

            if "text/html" not in r.headers.get("content-type", ""):
                continue

            title, text = _parse_html(r.text)
            if text.strip():
                results.append((url, title, text))

            from bs4 import BeautifulSoup
            soup = BeautifulSoup(r.text, "html.parser")
            for tag in soup.find_all("a", href=True):
                href = tag["href"].strip()
                absolute = urljoin(url, href)
                parsed = urlparse(absolute)
                clean = parsed._replace(fragment="", query="").geturl()
                if clean in visited or not _url_matches(clean):
                    continue
                queue.append(clean)

        return results


async def _fetch_sitemap_urls(domain: str, client: httpx.AsyncClient) -> list[str]:
    """Try common sitemap paths and return all <loc> URLs found.

    Handles both <urlset> (flat list) and <sitemapindex> (one level of child sitemaps).
    Checks robots.txt for a Sitemap: directive before falling back to /sitemap.xml.
    """
    import xml.etree.ElementTree as ET

    NS_SITEMAP = "http://www.sitemaps.org/schemas/sitemap/0.9"

    async def _parse_xml(text: str) -> list[str]:
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return []
        tag = root.tag.lower()
        if "sitemapindex" in tag:
            # Collect child sitemap URLs, then fetch each one (depth = 1)
            child_urls: list[str] = []
            for sitemap_el in root.findall(f"{{{NS_SITEMAP}}}sitemap"):
                loc = sitemap_el.findtext(f"{{{NS_SITEMAP}}}loc", "").strip()
                if loc:
                    child_urls.append(loc)
            all_locs: list[str] = []
            for child_url in child_urls[:10]:  # cap at 10 child sitemaps
                try:
                    cr = await client.get(child_url, headers=_DEFAULT_HEADERS, timeout=15)
                    cr.raise_for_status()
                    all_locs.extend(await _parse_xml(cr.text))
                except Exception:
                    pass
            return all_locs
        elif "urlset" in tag:
            return [
                el.text.strip()
                for el in root.findall(f".//{{{NS_SITEMAP}}}loc")
                if el.text and el.text.strip()
            ]
        return []

    base = f"https://{domain}"

    # 1. Check robots.txt for Sitemap: directive
    try:
        rb = await client.get(f"{base}/robots.txt", headers=_DEFAULT_HEADERS, timeout=10)
        if rb.status_code == 200:
            for line in rb.text.splitlines():
                if line.lower().startswith("sitemap:"):
                    sitemap_url = line.split(":", 1)[1].strip()
                    sr = await client.get(sitemap_url, headers=_DEFAULT_HEADERS, timeout=15)
                    sr.raise_for_status()
                    urls = await _parse_xml(sr.text)
                    if urls:
                        return urls
    except Exception:
        pass

    # 2. Try common sitemap paths
    for path in ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml"):
        try:
            sr = await client.get(f"{base}{path}", headers=_DEFAULT_HEADERS, timeout=15)
            if sr.status_code == 200 and ("xml" in sr.headers.get("content-type", "") or sr.text.lstrip().startswith("<")):
                urls = await _parse_xml(sr.text)
                if urls:
                    return urls
        except Exception:
            pass

    return []


def _parse_html(html: str) -> tuple[str, str]:
    """Extract (title, text) from HTML. Returns empty strings on failure."""
    try:
        import html2text
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        title = soup.title.string.strip() if soup.title and soup.title.string else ""

        converter = html2text.HTML2Text()
        converter.ignore_links = True
        converter.ignore_images = True
        text = converter.handle(html)
        return title, text
    except Exception:
        return "", ""


async def _extract_text(source: KnowledgeSource) -> str:
    if source.source_type == "url":
        # If content already populated (re-indexed from UI edit), use it directly
        if source.content:
            return source.content
        _, text = _parse_html(await _fetch_raw_html(source.source_uri or ""))
        return text
    # text and pdf both have pre-extracted content in the content column
    return source.content or ""


async def _fetch_raw_html(url: str) -> str:
    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        r = await client.get(url, headers=_DEFAULT_HEADERS)
        r.raise_for_status()
        return r.text


def extract_pdf_bytes(data: bytes) -> str:
    """Extract plain text from raw PDF bytes. Called at upload time, not at ingest time."""
    import io
    import pdfplumber
    pages: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                pages.append(text)
    return "\n\n".join(pages)


def _split_text(text: str) -> list[str]:
    """Split text into overlapping chunks, breaking at natural boundaries."""
    text = text.strip()
    if not text:
        return []

    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = start + _CHUNK_SIZE
        if end < len(text):
            for sep in ("\n\n", "\n", ". ", " "):
                pos = text.rfind(sep, start + _CHUNK_OVERLAP, end)
                if pos > start:
                    end = pos + len(sep)
                    break
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        start = end - _CHUNK_OVERLAP

    return chunks


async def _embed(chunks: list[str]) -> list[list[float]]:
    from app.core.config import settings
    api_key = settings.openai_api_key or os.getenv("OPENAI_API_KEY")
    if not chunks or not api_key:
        return []
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=api_key)
    response = await client.embeddings.create(input=chunks, model=_EMBED_MODEL)
    return [item.embedding for item in response.data]
