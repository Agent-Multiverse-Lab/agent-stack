"""显式导出各角色实体，供 Worker 同步注册。"""

from backend.services.agent_service.library.subagents.citation import CITATION_AGENT
from backend.services.agent_service.library.subagents.image_processing import IMAGE_AGENT
from backend.services.agent_service.library.subagents.search import SEARCH_AGENT

SUBAGENTS = (SEARCH_AGENT, CITATION_AGENT, IMAGE_AGENT)
