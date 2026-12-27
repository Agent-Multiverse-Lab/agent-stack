import asyncio
from typing import cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRunRequest, AgentSession, AgentTurn, Project, User
from backend.services.agent_service.repositories import AgentSessionRepository, ProjectRepository
from backend.services.workspace_service import allocate_directory, project_directory_base, require_workdir


def project_response(project: Project) -> dict:
    return {
        "project_id": str(project.project_id),
        "name": project.name,
        "workdir_path": project.workdir_path,
        "pinned": project.pinned_at is not None,
        "pinned_at": project.pinned_at,
        "created_at": project.created_at,
        "updated_at": project.updated_at,
    }


async def resolve_workdir(
    db: AsyncSession, *, uid: str, thread_id: str | None, project_id: str | None = None,
) -> str | None:
    """按会话或项目归属返回已绑定的目录。新对话和旧会话可以没有绑定。"""
    if thread_id is not None:
        session = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(thread_id, uid)
        if session is None:
            raise LookupError("Agent session not found")
        return getattr(session, "workdir_path", None)
    if project_id is not None:
        project = await ProjectRepository(db).require_for_user(uid, project_id)
        return cast(str | None, project.workdir_path)
    return None


async def list_projects(db: AsyncSession, *, uid: str) -> list[dict]:
    return [project_response(project) for project in await ProjectRepository(db).list_for_user(uid)]


async def list_history_candidates(db: AsyncSession, *, uid: str, query: str, offset: int, limit: int) -> dict:
    rows = await ProjectRepository(db).history_candidates(uid, query.strip(), offset, limit + 1)
    return {"items": rows[:limit], "has_more": len(rows) > limit}


async def _allocate_workdir(db: AsyncSession, uid: str, project_id: str) -> str:
    # 已绑定但暂时缺失的目录也必须保留，避免新会话接管历史目录。
    base = project_directory_base(uid, project_id)
    paths = await db.execute(select(Project.workdir_path).where(
        Project.uid == uid, Project.workdir_path.startswith(base),
    ))
    return await asyncio.to_thread(allocate_directory, uid, base, set(paths.scalars()))


async def lock_workspace_bindings(db: AsyncSession, uid: str) -> None:
    # 分配新目录、绑定已有目录和递归删除共用用户行锁，避免检查后才出现新绑定。
    await db.scalar(select(User.uid).where(User.uid == uid).with_for_update())


async def create_implicit_project(db: AsyncSession, *, uid: str) -> Project:
    await lock_workspace_bindings(db, uid)
    project_id = str(uuid4())
    path = await _allocate_workdir(db, uid, project_id)
    return await ProjectRepository(db).create(
        uid, "", project_id=project_id, workdir_path=path, managed=True, selection_status="implicit",
    )


async def create_project(
    db: AsyncSession, *, uid: str, name: str, workdir_path: str, key: str | None = None,
) -> dict:
    if not workdir_path:
        raise ValueError("请选择项目工作目录")
    await lock_workspace_bindings(db, uid)
    project_id = str(uuid4())
    if key is not None:
        project_id = str(uuid5(NAMESPACE_URL, f"project:{uid}:{key}"))
        existing = await db.scalar(select(Project).where(Project.uid == uid, Project.project_id == project_id))
        if existing:
            if existing.deleted_at or existing.name != name or existing.managed or existing.workdir_path != workdir_path:
                raise ValueError("该请求已用于其他项目配置")
            return project_response(existing)
    await require_workdir(uid, workdir_path)
    return project_response(await ProjectRepository(db).create(uid, name, project_id=project_id, workdir_path=workdir_path))


async def update_project(db: AsyncSession, *, uid: str, project_id: str, fields: dict) -> dict:
    if not fields:
        raise ValueError("未提供可更新的项目字段")
    if any(value is None for value in fields.values()):
        raise ValueError("更新字段不能为 null")
    repository = ProjectRepository(db)
    project = await repository.require_for_user(uid, project_id, for_update=True)
    return project_response(await repository.update(project, fields))


async def delete_project(db: AsyncSession, *, uid: str, project_id: str) -> None:
    repository = ProjectRepository(db)
    project = await repository.require_for_user(uid, project_id, for_update=True)
    members = (await db.execute(select(AgentSession).where(
        AgentSession.uid == uid, AgentSession.project_id == project_id, AgentSession.deleted_at.is_(None),
    ).order_by(AgentSession.id).with_for_update())).scalars().all()
    if members:
        pending = await db.scalar(select(AgentTurn.id).where(
            AgentTurn.agent_session_id.in_([m.id for m in members]), AgentTurn.finished_at.is_(None),
        ).limit(1))
        queued = await db.scalar(select(AgentRunRequest.request_id).where(
            AgentRunRequest.uid == uid, AgentRunRequest.thread_id.in_([m.thread_id for m in members]),
            AgentRunRequest.status == "queued",
        ).limit(1))
        if pending or queued:
            raise ValueError("请先结束项目中未完成的轮次和排队请求")
        await AgentSessionRepository(db).soft_delete_tree(agent_session_ids=[cast(int, m.id) for m in members], uid=uid)
    await repository.soft_delete(project)
