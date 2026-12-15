"""从应用配置读取 MCP 连接。禁用和无效的服务不会加入连接集合。"""

from datetime import timedelta
from typing import Any, cast

from langchain_mcp_adapters.sessions import Connection

from backend.configs import config


def _build_connection(raw: dict[str, Any]) -> Connection:
    """把一个远程 MCP Server 配置转换成 Adapter 配置。"""

    transport = str(raw.get("transport", raw.get("type", "streamable_http"))).replace("-", "_")
    if transport == "http":
        transport = "streamable_http"
    if transport == "stdio":
        raise ValueError("MCP Server 由外部常驻服务管理，不支持由后端启动 stdio 子进程")

    allowed_fields = {
        "sse": ("url", "headers", "timeout", "sse_read_timeout"),
        "streamable_http": (
            "url",
            "headers",
            "timeout",
            "sse_read_timeout",
            "terminate_on_close",
        ),
        "websocket": ("url",),
    }.get(transport)
    if allowed_fields is None:
        raise ValueError(f"不支持的 MCP transport：{transport}")
    if not raw.get("url"):
        raise ValueError(f"{transport} MCP Server 必须配置 url")

    connection: dict[str, Any] = {
        "transport": transport,
        **{name: raw[name] for name in allowed_fields if raw.get(name) is not None},
    }
    session_kwargs = dict(raw.get("session_kwargs") or {})
    session_kwargs.setdefault(
        "read_timeout_seconds",
        timedelta(seconds=float(config.mcp_tool_call_timeout_seconds)),
    )
    connection["session_kwargs"] = session_kwargs
    return cast(Connection, connection)


def load_connections() -> tuple[dict[str, Connection], dict[str, str]]:
    """读取项目配置，忽略禁用或无效的 Server。"""

    connections: dict[str, Connection] = {}
    errors: dict[str, str] = {}
    for server_name, raw in config.mcp_servers.items():
        if raw.get("enabled", True) is False:
            continue
        try:
            connections[server_name] = _build_connection(raw)
        except Exception as exc:
            errors[server_name] = f"{type(exc).__name__}: {exc}"
    return connections, errors
