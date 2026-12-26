"""Agent 公共导出的按需加载入口。"""

from typing import Any

__all__ = [
    "BaseAgent",
    "BaseContext",
    "LeaderAgent",
    "AgentStateDTO",
    "AgentStreamMessage",
    "AgentSessionEventType",
]


def __getattr__(name: str) -> Any:
    """按需加载 Agent，避免工具模块触发整套 Agent 注册。"""
    if name == "BaseAgent":
        from backend.agents.base_agent import BaseAgent

        return BaseAgent
    if name == "BaseContext":
        from backend.agents.base_context import BaseContext

        return BaseContext
    if name == "LeaderAgent":
        from backend.agents.buildin.leader.agent import LeaderAgent

        return LeaderAgent
    if name == "AgentSessionEventType":
        from backend.agents.event_types import AgentSessionEventType

        return AgentSessionEventType
    if name == "AgentStreamMessage":
        from backend.agents.stream_message import AgentStreamMessage

        return AgentStreamMessage
    if name == "AgentStateDTO":
        from backend.agents.base_state import AgentStateDTO

        return AgentStateDTO
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
