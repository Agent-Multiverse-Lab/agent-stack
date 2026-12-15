"""定义内置工具并为管理接口注册元数据。"""

from collections.abc import Callable
from typing import Any

from langchain_core.tools import BaseTool

from .repository import ToolMetadata as ToolMetadata
from .repository import register_tool as register_tool


def register(
    name_or_callable: str | Callable[..., Any] | None = None,
    *,
    description: str | None = None,
    args_schema: type | None = None,
    return_direct: bool = False,
    category: str = "",
    tags: list[str] | None = None,
    display_name: str = "",
    icon: str = "",
    config_guide: str = "",
):
    """基于 LangChain ``@tool`` 创建工具，并登记项目附加元数据。"""

    from langchain.tools import tool as langchain_tool

    decorator = langchain_tool(
        name_or_callable=name_or_callable,
        description=description,
        args_schema=args_schema,
        return_direct=return_direct,
    )

    def wrapper(func: Callable[..., Any]) -> BaseTool:
        tool_obj = decorator(func)
        return register_tool(
            tool_obj,
            ToolMetadata(
                category=category,
                tags=list(tags or []),
                display_name=display_name,
                icon=icon,
                config_guide=config_guide,
            ),
        )

    return wrapper
