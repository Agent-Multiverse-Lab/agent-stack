"""资料检索角色的预定义配置。"""

from backend.services.agent_service.library import AgentLibrary
from backend.services.agent_service.library.subagents.prompts.search.v6 import SYSTEM_PROMPT

SEARCH_AGENT = AgentLibrary(
    slug="search_agent",
    name="资料检索",
    description="检索资料、比较来源并整理证据",
    backend_id="SubAgentGraph",
    internal_only=True,
    context={"system_prompt": SYSTEM_PROMPT},
)
