"""进程内工具与展示元数据。每个进程只保存无会话状态的工具。"""

from copy import deepcopy
from dataclasses import dataclass, field

from langchain_core.tools import BaseTool


@dataclass(frozen=True, slots=True)
class ToolMetadata:
    """工具添加附加信息"""

    category: str = ""
    tags: list[str] = field(default_factory=list)
    display_name: str = ""
    icon: str = ""
    config_guide: str = ""


_tool_metadata: dict[str, ToolMetadata] = {}
_tool_instances: dict[str, BaseTool] = {}


def register_tool(tool_obj: BaseTool, metadata: ToolMetadata | None = None) -> BaseTool:
    """注册工具并附加元数据"""
    _tool_instances[tool_obj.name] = tool_obj
    _tool_metadata[tool_obj.name] = deepcopy(metadata or ToolMetadata())
    return tool_obj


def get_tool_metadata(tool_name: str) -> ToolMetadata | None:
    metadata = _tool_metadata.get(tool_name)
    return deepcopy(metadata) if metadata is not None else None


def get_registered_tools() -> list[BaseTool]:
    return list(_tool_instances.values())
