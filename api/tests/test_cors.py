"""Tests for the API's CORS allow-list (which browser origins may call it).

The dashboard (frontoffice.avansa.ai in prod) calls the API from another
origin, so the API must say yes to exactly the origins in CORS_ORIGINS and no
to everything else. The checks are browser preflight requests against
/healthz, built from whatever CORS_ORIGINS this run has configured.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.main import app

ALLOW_ORIGIN_HEADER = "access-control-allow-origin"


async def _preflight(origin: str) -> dict[str, str]:
    """Send a browser-style CORS preflight from `origin` and return the
    response headers (lowercased names)."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.options(
            "/healthz",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
    return {name.lower(): value for name, value in response.headers.items()}


def _configured_origin() -> str:
    """The first origin in CORS_ORIGINS; every run configures at least one."""
    origins = settings.cors_origins_list
    assert origins, "CORS_ORIGINS is empty; the tests need at least one origin"
    return origins[0]


@pytest.mark.asyncio
async def test_configured_origin_is_allowed() -> None:
    """A preflight from an origin listed in CORS_ORIGINS is approved: the
    response echoes that origin back in Access-Control-Allow-Origin."""
    origin = _configured_origin()
    headers = await _preflight(origin)
    assert headers.get(ALLOW_ORIGIN_HEADER) == origin


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_origin",
    [
        pytest.param(lambda o: o[:-1], id="configured-origin-missing-last-char"),
        pytest.param(lambda o: "https://evil.example", id="unrelated-origin"),
    ],
)
async def test_unlisted_origin_is_refused(make_origin: Callable[[str], str]) -> None:
    """Origins not in CORS_ORIGINS get no Access-Control-Allow-Origin header,
    so the browser blocks the call. Regression: CORS_ORIGINS used to reach the
    middleware as one raw comma-separated string, which Starlette checked by
    substring, so a fragment of a configured origin (its first n-1 characters)
    was wrongly allowed."""
    origin = make_origin(_configured_origin())
    headers = await _preflight(origin)
    assert ALLOW_ORIGIN_HEADER not in headers
