"""协作会话的命名、项目归属、继承和可见范围。"""

import re
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentSessionRepository, AgentTurnRepository
from backend.agents.services.waitpoints import build_agent_interrupt_message
from backend.database.models import Agent, AgentRun, AgentSession, AgentSessionRelation
from backend.database.repositories import ProjectRepository

MAX_DEPTH = 8


def identity(session: AgentSession) -> dict:
    return {
        "thread_id": session.thread_id,
        "agent_slug": session.agent_id,
        "project_id": session.project_id,
        "name": session.cooperation_name or "root",
        "path": session.cooperation_path or "/root",
        "root_thread_id": session.tree_root_thread_id or session.thread_id,
    }


async def create_member(
    db: AsyncSession, *, parent: AgentSession, caller: AgentRun, agent: Agent,
    name: str, mode: str, request_id: str, model: str, inherit: bool,
) -> AgentSession:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        raise ValueError("会话名称仅允许 1 到 64 位字母、数字、下划线或连字符")
    if parent.project_id:
        await ProjectRepository(db).require_for_user(caller.uid, parent.project_id)
    child = mode == "child"
    path = f"{parent.cooperation_path or '/root'}/{name}" if child else "/root"
    if len(path) > 1024 or path.count("/") - 1 > MAX_DEPTH:
        raise ValueError("已超过协作会话深度上限")
    thread_id = str(uuid5(NAMESPACE_URL, f"agent-stack:session:{request_id}"))
    root = (parent.tree_root_thread_id or parent.thread_id) if child else thread_id
    # 创建方已锁定父会话，同名检查与关系写入在同一事务内完成。
    if await db.scalar(select(AgentSession.id).where(
        AgentSession.uid == caller.uid, AgentSession.tree_root_thread_id == root,
        AgentSession.cooperation_path == path, AgentSession.deleted_at.is_(None),
    )) is not None:
        raise ValueError("同一父会话下已有同名协作会话")
    snapshot = parent.config_snapshot if inherit and parent.config_snapshot is not None else agent.agent_config
    sessions = AgentSessionRepository(db)
    member = await sessions.create_agent_session(
        uid=caller.uid, thread_id=thread_id, agent_slug=agent.slug, title=name,
        project_id=parent.project_id, tree_root_thread_id=root, cooperation_name=name,
        cooperation_path=path, config_snapshot=snapshot or {},
        agent_session_metadata={"model_spec": model, "backend_id": agent.backend_id},
    )
    if child:
        await sessions.create_session_relation(
            uid=caller.uid, parent_agent_session=parent, child_agent_session=member, created_by_run_id=caller.id,
        )
    return member


async def session_tree(db: AsyncSession, root: AgentSession, *, direct: bool = False) -> list[dict]:
    """按真实父子关系读取，路径只用于显示，不授予访问权。"""
    sessions = AgentSessionRepository(db)
    if direct:
        members = [root, *(await db.execute(
            select(AgentSession).join(
                AgentSessionRelation, AgentSessionRelation.child_agent_session_id == AgentSession.id,
            ).where(
                AgentSessionRelation.uid == root.uid, AgentSessionRelation.parent_agent_session_id == root.id,
                AgentSessionRelation.deleted_at.is_(None), AgentSession.uid == root.uid, AgentSession.deleted_at.is_(None),
            )
        )).scalars()]
    else:
        members = await sessions.list_tree_for_user(root_agent_session_id=root.id, uid=root.uid)
    views = await AgentTurnRepository(db).list_current_views(session_ids=[member.id for member in members], uid=root.uid)
    result = []
    for member in members:
        view = views.get(member.id)
        turn = view[0] if view else None
        run = view[1] if view else None
        point = (turn.waitpoint or {}) if turn else {}
        interaction = None
        if (not direct and turn and turn.status == "waiting" and point.get("kind") == "human" and point.get("id")
                and run and run.id == point.get("run_id") and run.agent_status == "interrupted"):
            interaction = {
                **build_agent_interrupt_message(
                    (run.run_metadata or {}).get("interrupt"), thread_id=member.thread_id, run_id=run.id,
                ),
                "created_by_run_id": run.id,
                "waitpoint_id": point["id"],
            }
        result.append({
            **identity(member),
            "turn_id": turn.id if turn else None,
            "run_id": turn.current_run_id if turn else None,
            "status": turn.status if turn else "idle",
            "waiting_for": point.get("kind"),
            **({} if direct else {"pending_interaction": interaction}),
        })
    return sorted(result, key=lambda item: item["path"])
