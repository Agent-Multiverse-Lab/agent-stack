"""顶层管理操作和成员对话的读取边界。"""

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


async def dialog_run_type(db, session: AgentSession) -> str:
    """已创建的子会话允许继续使用它的内部角色。公开入口仍需公开角色。"""
    root = getattr(session, "tree_root_thread_id", None)
    if not root or root == session.thread_id:
        return "chat"
    available = AgentSessionRepository.accessible_sessions(session.uid)
    if not await db.scalar(available.where(AgentSession.id == session.id)):
        raise LookupError("协作会话不存在")
    return "subagent"


async def require_dialog(sessions: AgentSessionRepository, uid: str, thread_id: str) -> AgentSession:
    """历史和普通输入可以访问协作成员，管理入口仍只接受根会话。"""
    session = await sessions.get_top_level_for_user(uid=uid, thread_id=thread_id)
    if session is None:
        session = await sessions.session.scalar(
            sessions.accessible_sessions(uid).where(AgentSession.thread_id == thread_id)
        )
    if session is None:
        raise LookupError("当前会话不存在或已删除")
    return session
