"""Tests for the Resend email sender (app.services.email).

HTTP is mocked with respx, so no test reaches Resend.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.core.config import settings
from app.services.email import send_email

_RESEND_URL = "https://api.resend.com/emails"


@pytest.fixture
def resend_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend Resend is set up (a key and a verified sender)."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test_key")
    monkeypatch.setattr(settings, "email_from", "Avansa Alerts <alerts@business.avansa.ai>")


@respx.mock
async def test_without_credentials_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local dev (no key): the send is skipped with "skipped_no_creds" and Resend is never called."""
    monkeypatch.setattr(settings, "resend_api_key", None)
    route = respx.post(_RESEND_URL)

    result = await send_email(["owner@example.com"], "Subject", "Body")

    assert result.status == "skipped_no_creds"
    assert not route.called


@pytest.mark.parametrize("recipients", [[], [""], ["  "]], ids=["empty", "blank", "spaces"])
@respx.mock
async def test_no_usable_recipient_sends_nothing(
    resend_configured: None, recipients: list[str]
) -> None:
    """No real address (empty list or blanks): status "no_recipient", no HTTP call."""
    route = respx.post(_RESEND_URL)

    result = await send_email(recipients, "Subject", "Body")

    assert result.status == "no_recipient"
    assert not route.called


@respx.mock
async def test_success_posts_the_message_and_returns_resends_id(resend_configured: None) -> None:
    """A good send: JSON with from/to/subject/text, a Bearer key, and Resend's id returned."""
    route = respx.post(_RESEND_URL).mock(return_value=httpx.Response(200, json={"id": "em_123"}))

    result = await send_email([" owner@example.com ", "partner@example.com"], "Alert", "Call Jane")

    assert (result.status, result.id) == ("sent", "em_123")
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer re_test_key"
    assert json.loads(request.content) == {
        "from": "Avansa Alerts <alerts@business.avansa.ai>",
        "to": ["owner@example.com", "partner@example.com"],
        "subject": "Alert",
        "text": "Call Jane",
    }


@respx.mock
async def test_an_http_error_comes_back_as_error_not_an_exception(resend_configured: None) -> None:
    """Resend rejects the send (422, e.g. unverified domain): status "error" with the code."""
    respx.post(_RESEND_URL).mock(return_value=httpx.Response(422, text="domain not verified"))

    result = await send_email(["owner@example.com"], "Alert", "Body")

    assert result.status == "error"
    assert result.error is not None and "Resend 422" in result.error


@respx.mock
async def test_a_network_failure_comes_back_as_error_not_an_exception(
    resend_configured: None,
) -> None:
    """Resend unreachable: status "error", never raised into the alert path."""
    respx.post(_RESEND_URL).mock(side_effect=httpx.ConnectError("no route"))

    result = await send_email(["owner@example.com"], "Alert", "Body")

    assert result.status == "error"
    assert result.error == "no route"
