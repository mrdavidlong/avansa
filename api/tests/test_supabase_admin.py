"""Unit tests for the Supabase admin client.

Focus: the invite redirect must travel as a `redirect_to` **query param** on the
invite URL (not buried in the JSON body's `data` metadata), or Supabase ignores
it and the invitee dead-ends on the sign-in page.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from app.services.supabase_admin import SupabaseAdmin


@pytest.mark.asyncio
@respx.mock
async def test_invite_sends_redirect_to_as_query_param() -> None:
    route = respx.post(url__startswith="https://proj.supabase.co/auth/v1/invite").mock(
        return_value=httpx.Response(200, json={"user": {"id": "sb-user-123"}})
    )

    admin = SupabaseAdmin(url="https://proj.supabase.co", service_role_key="svc-key")
    result = await admin.invite_user(
        email="new@biz.com",
        redirect_to="https://frontoffice.avansa.ai/auth/set-password",
    )

    assert result.via_stub is False
    assert result.user_id == "sb-user-123"

    # The redirect must be on the URL query string, not in the JSON body.
    request = route.calls.last.request
    query = parse_qs(urlsplit(str(request.url)).query)
    assert query["redirect_to"] == ["https://frontoffice.avansa.ai/auth/set-password"]
    assert b"data" not in request.content


@pytest.mark.asyncio
@respx.mock
async def test_invite_existing_email_sends_recovery() -> None:
    """A 422 email_exists (re-inviting a removed user whose Supabase identity
    still exists) is not a failure — we send a password-reset email instead so
    the invitee gets a fresh set-password link, and surface already_registered
    + recovery_sent so the caller re-creates the local membership."""
    respx.post(url__startswith="https://proj.supabase.co/auth/v1/invite").mock(
        return_value=httpx.Response(
            422,
            json={
                "code": 422,
                "error_code": "email_exists",
                "msg": "A user with this email address has already been registered",
            },
        )
    )
    recover = respx.post(url__startswith="https://proj.supabase.co/auth/v1/recover").mock(
        return_value=httpx.Response(200, json={})
    )

    admin = SupabaseAdmin(url="https://proj.supabase.co", service_role_key="svc-key")
    result = await admin.invite_user(
        email="dup@biz.com", redirect_to="https://frontoffice.avansa.ai/auth/set-password"
    )

    assert result.already_registered is True
    assert result.recovery_sent is True
    assert result.via_stub is False
    # The reset email carries the same set-password redirect as the invite.
    assert recover.called
    recover_url = str(recover.calls.last.request.url)
    assert "redirect_to=" in recover_url


@pytest.mark.asyncio
@respx.mock
async def test_invite_existing_email_degrades_when_recovery_fails() -> None:
    """Re-adding the membership has effectively succeeded by the time we try the
    recovery email, so a failed reset (e.g. rate limit, or an unconfirmed
    identity GoTrue won't recover) must NOT 502 the whole re-add. It degrades:
    already_registered=True but recovery_sent=False, so the UI can truthfully
    fall back to "sign in with your existing password / Forgot password"."""
    respx.post(url__startswith="https://proj.supabase.co/auth/v1/invite").mock(
        return_value=httpx.Response(422, json={"error_code": "email_exists", "msg": "x"})
    )
    respx.post(url__startswith="https://proj.supabase.co/auth/v1/recover").mock(
        return_value=httpx.Response(
            429, json={"error_code": "over_email_send_rate_limit", "msg": "rate limit"}
        )
    )

    admin = SupabaseAdmin(url="https://proj.supabase.co", service_role_key="svc-key")
    result = await admin.invite_user(email="dup@biz.com", redirect_to="https://x/y")

    assert result.already_registered is True
    assert result.recovery_sent is False  # truthful: no email went out
    assert result.via_stub is False


@pytest.mark.asyncio
async def test_invite_without_supabase_config_returns_stub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Force the unconfigured path even when the test env has real Supabase creds
    # (the constructor falls back to settings.* when given empty strings).
    from app.services import supabase_admin as mod

    monkeypatch.setattr(mod.settings, "supabase_url", None, raising=False)
    monkeypatch.setattr(mod.settings, "supabase_service_role_key", None, raising=False)

    admin = SupabaseAdmin(url="", service_role_key="")
    result = await admin.invite_user(email="new@biz.com", redirect_to="https://x/y")

    assert result.via_stub is True
    assert result.email == "new@biz.com"
