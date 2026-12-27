"""协作会话的命名、项目归属、继承和可见范围。"""

import re
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import Agent, AgentRun, AgentSession, AgentSessionRelation
from backend.services.agent_service.execution.waitpoints import build_agent_interrupt_message
from backend.services.agent_service.repositories import AgentSessionRepository, AgentTurnRepository, ProjectRepository
from backend.services.agent_service.repositories.cooperation_runtime import pending_queues
from backend.services.agent_service.repositories.cooperation_settings import get_cooperation_limits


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
        await ProjectRepository(db).require_for_user(caller.uid, parent.project_id, selectable_only=False)
    child = mode == "child"
    path = f"{parent.cooperation_path or '/root'}/{name}" if child else "/root"
    if child:
        limits = await get_cooperation_limits(db)
        if len(path) > 1024 or path.count("/") - 1 > limits.max_cooperation_depth:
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
        project_id=parent.project_id, workdir_path=parent.workdir_path, tree_root_thread_id=root, cooperation_name=name,
        cooperation_path=path, config_snapshot=snapshot or {},
        agent_session_metadata={"model_spec": model, "backend_id": agent.backend_id},
    )
    if child:
        await sessions.create_session_relation(
            uid=caller.uid, parent_agent_session=parent, child_agent_session=member, created_by_run_id=caller.id,
        )
    return member


async def resolve_target(db: AsyncSession, caller: AgentSession, target: str) -> AgentSession:
    """按稳定 ID 访问本人会话。路径只在本树有效，短名只解析直属成员。"""
    if not target or target != target.strip():
        raise LookupError("协作会话不存在")
    accessible = AgentSessionRepository.accessible_sessions(caller.uid)
    if not target.startswith("/"):
        found = await db.scalar(accessible.where(AgentSession.thread_id == target))
        if found is not None:
            return found
        if "/" in target:
            raise LookupError("请使用完整路径或会话 ID")
        target = f"{caller.cooperation_path or '/root'}/{target}"
    root_id = caller.tree_root_thread_id or caller.thread_id
    if target == "/root":
        member = await db.scalar(accessible.where(AgentSession.thread_id == root_id))
    else:
        member = await db.scalar(accessible.where(
            AgentSession.tree_root_thread_id == root_id, AgentSession.cooperation_path == target,
        ))
    if member is None:
        raise LookupError("协作会话不存在")
    return member


async def session_directory(db: AsyncSession, caller: AgentSession, scope: str, offset: int) -> list[dict]:
    """会话发现只返回运行摘要，不暴露历史、等待内容或模型配置。"""
    if scope not in {"project", "all"} or offset < 0:
        raise ValueError("查询范围为 project 或 all，偏移量不能为负")
    query = AgentSessionRepository.accessible_sessions(caller.uid)
    if scope == "project":
        query = query.where(AgentSession.project_id == caller.project_id).order_by(AgentSession.id)
    else:
        query = query.order_by(AgentSession.updated_at.desc(), AgentSession.id.desc()).offset(offset).limit(10)
    members = (await db.execute(query)).scalars().all()
    views = await AgentTurnRepository(db).list_current_views(session_ids=[item.id for item in members], uid=caller.uid)
    result = []
    for member in members:
        view = views.get(member.id)
        turn = view[0] if view else None
        result.append({
            **identity(member), "title": member.title,
            "turn_id": turn.id if turn else None,
            "status": turn.status if turn else "idle",
            "waiting_for": (turn.waitpoint or {}).get("kind") if turn else None,
        })
    return result


async def session_tree(db: AsyncSession, root: AgentSession, *, stopped: bool = False) -> list[dict]:
    """整树查询按真实关系加载成员和待办，不按名称前缀判断归属。"""
    tree = AgentSessionRepository.accessible_sessions(root.uid, root_thread_id=root.thread_id)
    members = (await db.execute(tree.order_by(AgentSession.id))).scalars().all()
    threads = {member.id: member.thread_id for member in members}
    edges = await db.execute(select(
        AgentSessionRelation.child_agent_session_id, AgentSessionRelation.parent_agent_session_id,
    ).where(
        AgentSessionRelation.uid == root.uid, AgentSessionRelation.deleted_at.is_(None),
        AgentSessionRelation.child_agent_session_id.in_(threads), AgentSessionRelation.parent_agent_session_id.in_(threads),
    ))
    parents = {child: threads[parent] for child, parent in edges}
    pending = await pending_queues(db, root.uid, members)
    views = await AgentTurnRepository(db).list_current_views(session_ids=[member.id for member in members], uid=root.uid)
    result = []
    for member in members:
        view = views.get(member.id)
        turn = view[0] if view else None
        run = view[1] if view else None
        point = (turn.waitpoint or {}) if turn else {}
        interaction = None
        if (turn and turn.status == "waiting" and point.get("kind") == "human" and point.get("id")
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
            "pending_interaction": interaction,
            "parent_thread_id": parents.get(member.id),
            "title": member.title,
            "agent_id": member.agent_id,
            "has_pending_input": member.thread_id in pending,
            "queue_paused": (stopped or member.queue_paused) and member.thread_id in pending,
        })
    return sorted(result, key=lambda item: item["path"])
