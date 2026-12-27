"""限制返回给模型的命令输出，沙箱的申请和释放由沙箱服务管理。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any, override

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from backend.sandbox.transport import MAX_OUTPUT_BYTES as MAX_EXECUTE_OUTPUT_BYTES


def _limit_execute_output(result: ToolMessage | Command[Any]) -> ToolMessage | Command[Any]:
    if isinstance(result, ToolMessage) and isinstance(result.content, str):
        content = result.content.encode("utf-8")
        if len(content) > MAX_EXECUTE_OUTPUT_BYTES:
            preview = content[:MAX_EXECUTE_OUTPUT_BYTES].decode("utf-8", errors="ignore")
            return result.model_copy(update={"content": preview + "\n[output truncated]"})
    if isinstance(result, Command) and isinstance(result.update, dict):
        messages = result.update.get("messages")
        if isinstance(messages, list):
            return replace(result, update={**result.update, "messages": [_limit_execute_output(m) for m in messages]})
    return result


class SandboxMiddleware(AgentMiddleware):
    """文件操作直接转发，只有 execute 的文本输出受限。"""

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        result = handler(request)
        return _limit_execute_output(result) if request.tool_call["name"] == "execute" else result

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        result = await handler(request)
        return _limit_execute_output(result) if request.tool_call["name"] == "execute" else result


def create_sandbox_middleware() -> SandboxMiddleware:
    return SandboxMiddleware()
