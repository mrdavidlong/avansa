"""Regression tests for the conftest guard that blocks real LLM calls in unit tests.

Planned cases:
- an unmarked test that reaches a provider chat model's network method (sync
  and async, both providers) raises RealLLMCallInUnitTestError — nothing is sent;
- a ``live_llm``-marked test is not blocked (the methods are the originals).
"""

from __future__ import annotations

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI

from tests.conftest import RealLLMCallInUnitTestError

_PROVIDER_MODELS = [
    pytest.param(lambda: ChatOpenAI(model="gpt-4o", api_key="sk-test"), id="openai"),
    pytest.param(
        lambda: ChatAnthropic(model="claude-sonnet-4-6", api_key="sk-ant-test"), id="anthropic"
    ),
]


@pytest.mark.parametrize("make_model", _PROVIDER_MODELS)
async def test_async_call_is_blocked_without_marker(make_model) -> None:  # noqa: ANN001
    with pytest.raises(RealLLMCallInUnitTestError, match="mark it `live_llm`"):
        await make_model().ainvoke([HumanMessage(content="hi")])


@pytest.mark.parametrize("make_model", _PROVIDER_MODELS)
def test_sync_call_is_blocked_without_marker(make_model) -> None:  # noqa: ANN001
    with pytest.raises(RealLLMCallInUnitTestError):
        make_model().invoke([HumanMessage(content="hi")])


@pytest.mark.live_llm
def test_live_llm_marker_leaves_provider_methods_untouched() -> None:
    """Free check (no request is made): the guard skips marked tests."""
    from langchain_core.language_models.chat_models import BaseChatModel

    for model_cls in (ChatOpenAI, ChatAnthropic):
        assert "_refuse" not in model_cls._agenerate.__qualname__
        assert issubclass(model_cls, BaseChatModel)
