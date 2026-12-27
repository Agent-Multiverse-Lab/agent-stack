"""按用户和有效协作关系访问会话，目录管理操作单独限定顶层。"""

from backend.infrastructure.database.models import AgentSession
from backend.services.agent_service.repositories import AgentSessionRepository


async def require_thread(sessions: AgentSessionRepository, uid: str, thread_id: str) -> AgentSession:
    """普通操作按目标会话授权。子会话须从当前用户的根会话沿有效关系可达。"""
    session = await sessions.get_top_level_for_user(uid=uid, thread_id=thread_id)
    if session is None:
        session = await sessions.session.scalar(
            sessions.accessible_sessions(uid).where(AgentSession.thread_id == thread_id)
        )
    if session is None:
        raise LookupError("当前会话不存在或已删除")
    return session


async def require_root_thread(sessions: AgentSessionRepository, uid: str, thread_id: str) -> AgentSession:
    """目录中的独立会话才允许置顶、归档整树等操作。"""
    root = await sessions.get_top_level_for_user(uid=uid, thread_id=thread_id)
    if root is None:
        raise LookupError("当前会话不存在或已删除")
    return root


def check_expected_root(session: AgentSession, root_thread_id: str | None) -> None:
    """旧客户端可附带根标识作为断言。授权始终来自目标会话自身。"""
    if root_thread_id is not None and root_thread_id != (session.tree_root_thread_id or session.thread_id):
        raise LookupError("协作会话不存在")


async def dialog_run_type(db, session: AgentSession) -> str:
    """已创建的子会话允许继续使用它的内部角色。公开入口仍需公开角色。"""
    root = getattr(session, "tree_root_thread_id", None)
    if not root or root == session.thread_id:
        return "chat"
    available = AgentSessionRepository.accessible_sessions(session.uid, root_thread_id=root)
    if not await db.scalar(available.where(AgentSession.id == session.id)):
        raise LookupError("协作会话不存在")
    return "subagent"
