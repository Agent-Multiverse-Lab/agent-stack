import asyncio
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import AgentRunRequest, AgentSession, AgentTurn, Project, User
from backend.database.repositories import ProjectRepository
from backend.workspace.bindings import allocate_project, require_workdir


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


async def list_projects(db: AsyncSession, *, uid: str) -> list[dict]:
    return [project_response(project) for project in await ProjectRepository(db).list_for_user(uid)]


async def create_project(
    db: AsyncSession, *, uid: str, name: str, workdir_path: str | None = None, key: str | None = None, managed: bool = False,
) -> dict:
    if managed and workdir_path is not None:
        raise ValueError("自动创建目录时不能指定已有目录")
    project_id = str(uuid4())
    if key is not None:
        await db.scalar(select(User.uid).where(User.uid == uid).with_for_update())
        project_id = str(uuid5(NAMESPACE_URL, f"project:{uid}:{key}"))
        existing = await db.scalar(select(Project).where(Project.uid == uid, Project.project_id == project_id))
        if existing:
            if existing.deleted_at or existing.name != name or existing.managed != managed or (
                not managed and existing.workdir_path != workdir_path
            ):
                raise ValueError("该请求已用于其他项目配置")
            return project_response(existing)
    if managed:
        workdir_path = await asyncio.to_thread(allocate_project, uid, project_id)
    await require_workdir(uid, workdir_path)
    return project_response(await ProjectRepository(db).create(uid, name, project_id=project_id, workdir_path=workdir_path, managed=managed))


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
    if project.workdir_path:
        # 只归档使用本项目目录的会话。跨目录关联的会话由 soft_delete 解除归属。
        members = (await db.execute(select(AgentSession).where(
            AgentSession.uid == uid, AgentSession.project_id == project_id, AgentSession.deleted_at.is_(None),
            AgentSession.workdir_path == project.workdir_path,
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
            from backend.agents.repositories import AgentSessionRepository

            await AgentSessionRepository(db).soft_delete_tree(agent_session_ids=[m.id for m in members], uid=uid)
    await repository.soft_delete(project)
