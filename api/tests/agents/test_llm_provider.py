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


def test_build_llm_uses_configured_openai_model():
    from app.core.config import Settings

    with patch("app.agents.graph.settings", Settings(llm_provider="openai", openai_model="gpt-4o-mini", openai_api_key="sk-test")):
        from app.agents.graph import _build_llm

        llm = _build_llm()
        assert llm.model_name == "gpt-4o-mini"


def test_build_llm_uses_configured_anthropic_model():
    from app.core.config import Settings

    with patch("app.agents.graph.settings", Settings(llm_provider="anthropic", anthropic_model="claude-haiku-4-5-20251001", anthropic_api_key="ant-test")):
        from app.agents.graph import _build_llm

        llm = _build_llm()
        assert "haiku" in llm.model.lower()


async def test_vapi_assistant_uses_openai_provider():
    """render_vapi_assistant model block reflects LLM_PROVIDER=openai."""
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

    with patch(
        "app.agents.config.agent_config_service.settings",
        Settings(llm_provider="openai", openai_model="gpt-4o", openai_api_key="sk-test"),
    ):
        result = await svc.render_vapi_assistant("22222222-2222-2222-2222-222222222222", None)

    assert result["model"]["provider"] == "openai"
    assert result["model"]["model"] == "gpt-4o"


async def test_vapi_assistant_uses_anthropic_provider():
    """render_vapi_assistant model block reflects LLM_PROVIDER=anthropic."""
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

    with patch(
        "app.agents.config.agent_config_service.settings",
        Settings(llm_provider="anthropic", anthropic_model="claude-sonnet-4-6", anthropic_api_key="ant-test"),
    ):
        result = await svc.render_vapi_assistant("22222222-2222-2222-2222-222222222222", None)

    assert result["model"]["provider"] == "anthropic"
    assert result["model"]["model"] == "claude-sonnet-4-6"
