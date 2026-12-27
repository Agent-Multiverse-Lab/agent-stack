"""按配置的 MCP 服务发现、选择并调用工具。"""

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from time import monotonic
from typing import Any

from langchain_core.tools import BaseTool

from backend.infrastructure.observability import logger

from .catalog import Discovery, build_discovery, publish_discovery, read_discovery
from .client import (
    _CALL_SEMAPHORE,
    _CONFIG_ERRORS,
    _CONNECTIONS,
    _SERVER_ERRORS,
    _TOOL_CALL_TIMEOUT_SECONDS,
    _load_server_tools,
    get_mcp_client,
)
from .registry import build_registry

_TOOLS: dict[str, BaseTool] = {}
_TOOL_ROUTES: dict[str, tuple[str, str]] = {}
_TOOLS_LOADED = False
_TOOLS_LOCK = asyncio.Lock()
_DISCOVERY: Discovery | None = None
_NEXT_CACHE_CHECK = 0.0


def list_mcp_servers() -> tuple[str, ...]:
    """列出已经配置并启用的 MCP Server。"""

    return tuple(sorted(_CONNECTIONS))


async def read_mcp_catalog() -> tuple[dict[str, str | None], Discovery | None]:
    """查询配置和共享快照，不创建客户端或触发工具发现。"""
    transports = {}
    for name in list_mcp_servers():
        transport = _CONNECTIONS[name].get("transport")
        transports[name] = transport if transport in ("streamable_http", "sse", "websocket") else None
    return transports, await read_discovery(_CONNECTIONS)


def selected_mcp_servers(server_names: Sequence[str] | None) -> set[str]:
    """空集合表示全部。保留失效的显式选择，避免误判为全部。"""
    return {str(name).strip() for name in server_names or () if str(name).strip()}


def get_mcp_server_errors() -> dict[str, str]:
    """返回最近一次工具发现或调用产生的 Server 错误。"""

    return dict(_SERVER_ERRORS)


async def get_mcp_tools(
    server_names: Sequence[str] | None = None,
) -> tuple[BaseTool, ...]:
    """按 Server 名称获取 MCP 工具；首次调用时自动发现并缓存。"""

    async with _TOOLS_LOCK:
        if not _TOOLS_LOADED:
            await _reload_mcp_tools()
        elif _DISCOVERY is not None and monotonic() >= _NEXT_CACHE_CHECK:
            await _share_discovery(if_missing=True)

        selected_servers = selected_mcp_servers(server_names)
        tools = (
            tool
            for tool_name, tool in _TOOLS.items()
            if (
                not selected_servers
                or _TOOL_ROUTES[tool_name][0] in selected_servers
            )
        )
        return tuple(sorted(tools, key=lambda tool: tool.name))


async def refresh_mcp_tools() -> tuple[BaseTool, ...]:
    """重新发现全部 MCP 工具。"""

    async with _TOOLS_LOCK:
        await _reload_mcp_tools()
        return tuple(sorted(_TOOLS.values(), key=lambda tool: tool.name))


async def get_mcp_tool(tool_name: str) -> BaseTool | None:
    """按 Adapter 生成的完整名称获取工具。"""

    await get_mcp_tools()
    return _TOOLS.get(tool_name)


async def call_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> Any:
    """直接调用 MCP 工具并保留原始 MCP 结果。"""

    if await get_mcp_tool(tool_name) is None:
        raise KeyError(f"MCP 工具不存在：{tool_name}")
    server_name, original_tool_name = _TOOL_ROUTES[tool_name]

    try:
        async with _CALL_SEMAPHORE:
            async with asyncio.timeout(_TOOL_CALL_TIMEOUT_SECONDS):
                async with get_mcp_client().session(server_name) as session:
                    result = await session.call_tool(
                        original_tool_name,
                        dict(arguments or {}),
                        read_timeout_seconds=timedelta(seconds=_TOOL_CALL_TIMEOUT_SECONDS),
                    )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        _SERVER_ERRORS[server_name] = error
        raise RuntimeError(f"MCP 工具调用失败：{tool_name}；{error}") from exc

    _SERVER_ERRORS.pop(server_name, None)
    return result


async def _reload_mcp_tools() -> None:
    """并行发现工具，并隔离单个 Server 的失败。"""

    global _TOOLS, _TOOL_ROUTES, _TOOLS_LOADED, _DISCOVERY

    results = await asyncio.gather(*(_load_server_tools(name) for name in _CONNECTIONS))
    tools, routes, errors, loaded_server_count = build_registry(results, _CONFIG_ERRORS)
    _TOOLS = tools
    _TOOL_ROUTES = routes
    _SERVER_ERRORS.clear()
    _SERVER_ERRORS.update(errors)
    _TOOLS_LOADED = True
    _DISCOVERY = build_discovery(_CONNECTIONS, routes, errors) if _CONNECTIONS else None
    await _share_discovery(if_missing=False)
    logger.info(
        "MCP 工具加载完成：servers=%s, tools=%s, failed=%s",
        loaded_server_count,
        len(_TOOLS),
        len(_SERVER_ERRORS),
    )


async def _share_discovery(*, if_missing: bool) -> None:
    """长驻 Worker 仅在使用工具时低频补回过期缓存，保留原发现时间。"""
    global _NEXT_CACHE_CHECK
    if _DISCOVERY is not None:
        _NEXT_CACHE_CHECK = monotonic() + 300
        await publish_discovery(_CONNECTIONS, _DISCOVERY, if_missing=if_missing)
