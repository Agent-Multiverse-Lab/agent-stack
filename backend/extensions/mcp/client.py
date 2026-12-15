from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.interceptors import (
    MCPToolCallRequest,
    MCPToolCallResult,
)

from backend.configs import config

from .repository import load_connections

_CONNECT_TIMEOUT_SECONDS = float(config.mcp_connect_timeout_seconds)
_TOOL_CALL_TIMEOUT_SECONDS = float(config.mcp_tool_call_timeout_seconds)


_CONNECTIONS, _CONFIG_ERRORS = load_connections()
_SERVER_ERRORS = dict(_CONFIG_ERRORS)
_CALL_SEMAPHORE = asyncio.Semaphore(config.mcp_max_concurrency)


async def _intercept_tool_call(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest],
        Awaitable[MCPToolCallResult],
    ],
) -> MCPToolCallResult:
    """限制直接交给 Agent 的 MCP 工具并发和调用时间。"""

    try:
        async with _CALL_SEMAPHORE:
            async with asyncio.timeout(_TOOL_CALL_TIMEOUT_SECONDS):
                result = await handler(request)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _SERVER_ERRORS[request.server_name] = f"{type(exc).__name__}: {exc}"
        raise

    _SERVER_ERRORS.pop(request.server_name, None)
    return result


def get_mcp_client() -> MultiServerMCPClient:
    """创建一个 LangChain MCP Adapter 客户端。"""

    return MultiServerMCPClient(
        _CONNECTIONS,
        tool_interceptors=[_intercept_tool_call],
        tool_name_prefix=True,
    )


async def _load_server_tools(
    server_name: str,
) -> tuple[str, tuple[BaseTool, ...], str | None]:
    """发现一个 MCP Server 的工具。"""

    try:
        async with asyncio.timeout(_CONNECT_TIMEOUT_SECONDS):
            tools = await get_mcp_client().get_tools(server_name=server_name)
        return server_name, tuple(tools), None
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return server_name, (), f"{type(exc).__name__}: {exc}"
