"""Agent 公共导出的按需加载入口。"""

from typing import Any

from .errors import AgentRunConflictError

__all__ = [
    "AgentRunConflictError",
    "download_attachment",
    "resolve_workdir",
    "BaseAgent",
    "BaseContext",
    "LeaderAgent",
    "AgentStateDTO",
    "AgentStreamMessage",
    "AgentSessionEventType",
]


def __getattr__(name: str) -> Any:
    """按需加载 Agent，避免工具模块触发整套 Agent 注册。"""
    if name == "download_attachment":
        from .attachments import download_attachment

        return download_attachment
    if name == "resolve_workdir":
        from .projects import resolve_workdir

        return resolve_workdir
    if name == "BaseAgent":
        from backend.services.agent_service.base_agent import BaseAgent

        return BaseAgent
    if name == "BaseContext":
        from backend.services.agent_service.base_context import BaseContext

        return BaseContext
    if name == "LeaderAgent":
        from backend.services.agent_service.buildin.leader.agent import LeaderAgent

        return LeaderAgent
    if name == "AgentSessionEventType":
        from backend.services.agent_service.event_types import AgentSessionEventType

        return AgentSessionEventType
    if name == "AgentStreamMessage":
        from backend.services.agent_service.stream_message import AgentStreamMessage

        return AgentStreamMessage
    if name == "AgentStateDTO":
        from backend.services.agent_service.base_state import AgentStateDTO

        return AgentStateDTO
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
