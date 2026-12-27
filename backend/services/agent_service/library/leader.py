"""默认对话入口。"""

from backend.services.agent_service.library import AgentLibrary

LEADER_AGENT = AgentLibrary(
    slug="LeaderAgent",
    name="leader_agent",
    description="通用多智能体编排器",
    backend_id="LeaderAgent",
    context={},
)
