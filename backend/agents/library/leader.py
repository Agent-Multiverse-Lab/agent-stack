"""顶层编排角色。"""

from backend.agents.library import AgentLibrary

LEADER_AGENT = AgentLibrary(
    slug="LeaderAgent",
    name="leader_agent",
    description="通用多智能体编排器",
    backend_id="LeaderAgent",
    context={},
)
