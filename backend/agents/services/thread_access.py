"""用户可见的顶层会话边界。"""

from backend.agents.repositories import AgentSessionRepository
from backend.database.models import AgentSession


async def require_thread(
    agent_sessions: AgentSessionRepository,
    uid: str,
    thread_id: str,
) -> AgentSession:
    """读取当前用户未删除的顶层对话。"""
    agent_session = await agent_sessions.get_top_level_for_user(
        uid=uid,
        thread_id=thread_id,
    )
    if agent_session is None:
        raise LookupError("当前会话不存在或已删除")
    return agent_session
