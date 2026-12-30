"""每次模型调用只投影本次输入和最近一条有用量的回答。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from langchain.agents.middleware.types import ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from backend.services.agent_service.middlewares.token_usage_middleware import TokenUsageMiddleware


def test_snapshot_counts_current_prompt_and_keeps_latest_numeric_usage():
    prompt = HumanMessage(content="天气如何？")
    tool = {"type": "function", "function": {"name": "weather", "description": "查询天气", "parameters": {"type": "object", "properties": {}}}}
    request = SimpleNamespace(system_message=SystemMessage(content="只回答天气问题"), messages=[prompt], tools=[tool])
    usage = {"input_tokens": 20, "output_tokens": 4, "total_tokens": 24}
    response = ModelResponse(
        result=[
            AIMessage(content="旧回答", usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}),
            AIMessage(content="晴", usage_metadata={**usage, "input_token_details": {"cache_read": 2}}),
            ToolMessage(content="完成", tool_call_id="weather-1"),
            AIMessage(content="没有用量的附言"),
        ]
    )

    result = TokenUsageMiddleware().wrap_model_call(request, lambda _: response)

    assert result.model_response is response
    snapshot = result.command.update["token_usage"]
    assert snapshot["message_count"] == 2
    assert snapshot["tool_count"] == 1
    assert snapshot["estimated_input_tokens"] > 0
    assert snapshot["model_usage"] == usage
    assert request.messages == [prompt]


def test_async_call_without_usage_does_not_inherit_previous_counts():
    request = SimpleNamespace(system_message=None, messages=[HumanMessage(content="继续")], tools=[], state={"token_usage": {"model_usage": {"total_tokens": 42}}})
    response = ModelResponse(result=[AIMessage(content="好")])
    handler = AsyncMock(return_value=response)

    result = asyncio.run(TokenUsageMiddleware().awrap_model_call(request, handler))

    handler.assert_awaited_once_with(request)
    assert result.model_response is response
    snapshot = result.command.update["token_usage"]
    assert snapshot["message_count"] == 1
    assert snapshot["tool_count"] == 0
    assert snapshot["model_usage"] == {}
