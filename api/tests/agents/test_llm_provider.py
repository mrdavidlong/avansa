"""Tests that _build_llm() returns the right class based on LLM_PROVIDER."""

from unittest.mock import patch

import pytest


def test_build_llm_returns_openai_by_default():
    from app.core.config import Settings

    with patch("app.agents.graph.settings", Settings(llm_provider="openai", openai_api_key="sk-test")):
        from app.agents.graph import _build_llm

        llm = _build_llm()
        assert "ChatOpenAI" in type(llm).__name__


def test_build_llm_returns_anthropic_when_configured():
    from app.core.config import Settings

    with patch("app.agents.graph.settings", Settings(llm_provider="anthropic", anthropic_api_key="ant-test")):
        from app.agents.graph import _build_llm

        llm = _build_llm()
        assert "ChatAnthropic" in type(llm).__name__


def test_build_llm_uses_configured_openai_chat_model():
    from app.core.config import Settings

    with patch("app.agents.graph.settings", Settings(llm_provider="openai", openai_chat_model="gpt-4o-mini", openai_api_key="sk-test")):
        from app.agents.graph import _build_llm

        llm = _build_llm()
        assert llm.model_name == "gpt-4o-mini"


def test_build_llm_uses_configured_anthropic_chat_model():
    from app.core.config import Settings

    with patch("app.agents.graph.settings", Settings(llm_provider="anthropic", anthropic_chat_model="claude-haiku-4-5-20251001", anthropic_api_key="ant-test")):
        from app.agents.graph import _build_llm

        llm = _build_llm()
        assert "haiku" in llm.model.lower()


async def test_vapi_assistant_uses_openai_voice_model():
    """render_vapi_assistant model block reflects LLM_PROVIDER=openai and uses
    the voice-specific model (gpt-4o-mini default) — distinct from chat which
    stays on openai_chat_model (gpt-4o default)."""
    from app.agents.config.agent_config_service import AgentConfigService
    from app.core.config import Settings

    svc = AgentConfigService()

    async def fake_load_config(business_id, db):
        from unittest.mock import MagicMock

        biz = MagicMock()
        biz.name = "Test HVAC"
        biz.timezone = "America/Los_Angeles"
        biz.vertical = "hvac"
        biz.settings_json = {}
        agent = MagicMock()
        agent.tone = "friendly_concise"
        agent.instructions = None
        return biz, agent, []

    svc._load_config = fake_load_config  # type: ignore[method-assign]

    async def fake_render_system_prompt(business_id, db, for_vapi=False):
        return "You are a test receptionist."

    svc.render_system_prompt = fake_render_system_prompt  # type: ignore[method-assign]

    async def fake_bookable_provider_names(business_id, db):
        return []

    svc._bookable_provider_names = fake_bookable_provider_names  # type: ignore[method-assign]

    with patch(
        "app.agents.config.agent_config_service.settings",
        Settings(
            llm_provider="openai",
            openai_chat_model="gpt-4o",  # chat — should NOT appear in voice output
            openai_voice_model="gpt-4o-mini",
            openai_api_key="sk-test",
        ),
    ):
        result = await svc.render_vapi_assistant("22222222-2222-2222-2222-222222222222", None)

    assert result["model"]["provider"] == "openai"
    assert result["model"]["model"] == "gpt-4o-mini"


async def test_vapi_assistant_uses_anthropic_voice_model():
    """render_vapi_assistant model block reflects LLM_PROVIDER=anthropic and uses
    the voice-specific model (haiku default) — distinct from chat (sonnet default)."""
    from app.agents.config.agent_config_service import AgentConfigService
    from app.core.config import Settings

    svc = AgentConfigService()

    async def fake_load_config(business_id, db):
        from unittest.mock import MagicMock

        biz = MagicMock()
        biz.name = "Test HVAC"
        biz.timezone = "America/Los_Angeles"
        biz.vertical = "hvac"
        biz.settings_json = {}
        agent = MagicMock()
        agent.tone = "friendly_concise"
        agent.instructions = None
        return biz, agent, []

    svc._load_config = fake_load_config  # type: ignore[method-assign]

    async def fake_render_system_prompt(business_id, db, for_vapi=False):
        return "You are a test receptionist."

    svc.render_system_prompt = fake_render_system_prompt  # type: ignore[method-assign]

    async def fake_bookable_provider_names(business_id, db):
        return []

    svc._bookable_provider_names = fake_bookable_provider_names  # type: ignore[method-assign]

    with patch(
        "app.agents.config.agent_config_service.settings",
        Settings(
            llm_provider="anthropic",
            anthropic_chat_model="claude-sonnet-4-6",  # chat — should NOT appear in voice output
            anthropic_voice_model="claude-haiku-4-5-20251001",
            anthropic_api_key="ant-test",
        ),
    ):
        result = await svc.render_vapi_assistant("22222222-2222-2222-2222-222222222222", None)

    assert result["model"]["provider"] == "anthropic"
    assert result["model"]["model"] == "claude-haiku-4-5-20251001"


def test_chat_and_voice_models_are_independent():
    """Setting openai_model (chat) doesn't bleed into openai_voice_model and vice versa."""
    from app.core.config import Settings

    s = Settings(
        llm_provider="openai",
        openai_chat_model="gpt-4o",
        openai_voice_model="gpt-4o-mini",
        openai_api_key="sk-test",
    )
    assert s.chat_model == "gpt-4o"
    assert s.voice_model == "gpt-4o-mini"

    s2 = Settings(
        llm_provider="anthropic",
        anthropic_chat_model="claude-sonnet-4-6",
        anthropic_voice_model="claude-haiku-4-5-20251001",
        anthropic_api_key="ant-test",
    )
    assert s2.chat_model == "claude-sonnet-4-6"
    assert s2.voice_model == "claude-haiku-4-5-20251001"


def test_background_model_is_independent_of_voice():
    """Retuning voice must not drag the background classifier along with it.

    voice_model is chosen for first-token latency; background_model is chosen
    for cost per call. They default to the same model today, which is exactly
    why the coupling would go unnoticed without this test.
    """
    from app.core.config import Settings

    s = Settings(
        llm_provider="openai",
        openai_voice_model="gpt-4o",  # voice retuned to a premium model
        openai_background_model="gpt-4o-mini",
        openai_api_key="sk-test",
    )
    assert s.voice_model == "gpt-4o"
    assert s.background_model == "gpt-4o-mini"

    s2 = Settings(
        llm_provider="anthropic",
        anthropic_voice_model="claude-sonnet-4-6",
        anthropic_background_model="claude-haiku-4-5-20251001",
        anthropic_api_key="ant-test",
    )
    assert s2.voice_model == "claude-sonnet-4-6"
    assert s2.background_model == "claude-haiku-4-5-20251001"


def test_build_llm_honors_explicit_model_override():
    """_build_llm(model=...) overrides chat_model; no arg keeps existing behavior."""
    from app.core.config import Settings

    with patch(
        "app.agents.graph.settings",
        Settings(
            llm_provider="openai",
            openai_chat_model="gpt-4o",
            openai_background_model="gpt-4o-mini",
            openai_api_key="sk-test",
        ),
    ):
        from app.agents.graph import _build_llm

        assert _build_llm().model_name == "gpt-4o"
        assert _build_llm(model="gpt-4o-mini").model_name == "gpt-4o-mini"
