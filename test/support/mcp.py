"""通过应用配置加载测试用的 MCP 目录，无需连接远程服务。"""

from contextlib import contextmanager

from backend.configs import config
from backend.services.extension_service.mcp import service
from backend.services.extension_service.mcp.repository import load_connections


@contextmanager
def mcp_servers(*names: str):
    original = config.mcp_servers
    connections = service._CONNECTIONS.copy()
    try:
        config.mcp_servers = {
            name: {"url": f"https://{name}.invalid/mcp", "headers": {"Authorization": "hidden-token"}}
            for name in names
        }
        servers, errors = load_connections()
        if errors:
            raise ValueError(errors)
        service._CONNECTIONS.clear()
        service._CONNECTIONS.update(servers)
        yield
    finally:
        service._CONNECTIONS.clear()
        service._CONNECTIONS.update(connections)
        config.mcp_servers = original
