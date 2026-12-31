"""只在发现完成时替换一整份工具路由。"""

from langchain_core.tools import BaseTool


def build_registry(results, config_errors: dict[str, str]):
    tools: dict[str, BaseTool] = {}
    routes: dict[str, tuple[str, str]] = {}
    errors = dict(config_errors)
    loaded_server_count = 0

    for server_name, loaded_tools, error in results:
        if error is not None:
            errors[server_name] = error
            continue

        loaded_server_count += 1
        prefix = f"{server_name}_"
        for tool in loaded_tools:
            if tool.name in tools or not tool.name.startswith(prefix):
                errors[server_name] = f"MCP 工具完整名称冲突：{tool.name}"
                continue
            tool.metadata = {**(getattr(tool, "metadata", None) or {}), "mcp_server": server_name}
            tools[tool.name] = tool
            routes[tool.name] = (server_name, tool.name[len(prefix) :])

    return tools, routes, errors, loaded_server_count
