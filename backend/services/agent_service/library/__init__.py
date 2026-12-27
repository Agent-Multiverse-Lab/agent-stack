"""Agent 属性模型及启动时用于补齐数据库记录的角色预设。"""

from copy import deepcopy
from dataclasses import dataclass
from importlib import import_module
from pkgutil import walk_packages
from typing import Any

from backend.services.agent_service.base_context import BaseContext, validate_agent_config


@dataclass(kw_only=True, frozen=True)
class AgentLibrary:
    slug: str
    name: str
    description: str
    backend_id: str
    context: dict[str, Any]
    internal_only: bool = False

    def __post_init__(self) -> None:
        if not self.slug.strip() or not self.name.strip():
            raise ValueError("Agent slug 和名称不能为空")
        if self.backend_id not in {"LeaderAgent", "SubAgentGraph"}:
            raise ValueError(f"未知 Agent backend：{self.backend_id}")
        validate_agent_config(self.context)
        object.__setattr__(self, "context", deepcopy(self.context))

    def validate_context(self, context_class: type[BaseContext]) -> None:
        validate_agent_config(self.context, context_class)


def discover_agents() -> dict[str, AgentLibrary]:
    """递归收集 library 中的 AgentLibrary 实例，重复导出合并，同 slug 的不同实例报错。"""
    agents: dict[str, AgentLibrary] = {}
    sources: dict[str, str] = {}
    for module_info in walk_packages(__path__, prefix=f"{__name__}."):
        module = import_module(module_info.name)
        for value in vars(module).values():
            if not isinstance(value, AgentLibrary):
                continue
            existing = agents.get(value.slug)
            if existing is not None and existing is not value:
                raise ValueError(f"Agent slug 重复：{value.slug}（{sources[value.slug]}、{module.__name__}）")
            agents[value.slug] = value
            sources.setdefault(value.slug, module.__name__)
    return agents
