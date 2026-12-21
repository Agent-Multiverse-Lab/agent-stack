import asyncio
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import Project
from backend.database.repositories import ProjectRepository
from backend.workspace.bindings import allocate_task, open_workdir, relative_path


class ProjectConflict(ValueError):
    """请求号已使用或项目被占用。"""


def project_response(project: Project) -> dict:
    return {
        "project_id": str(project.project_id),
        "name": project.name,
        "workdir_path": project.workdir_path,
        "directory_mode": project.directory_mode,
        "pinned": project.pinned_at is not None,
        "pinned_at": project.pinned_at,
        "created_at": project.created_at,
        "updated_at": project.updated_at,
    }


async def list_projects(db: AsyncSession, *, uid: str) -> list[dict]:
    return [project_response(project) for project in await ProjectRepository(db).list_for_user(uid)]


async def create_project(db: AsyncSession, *, uid: str, name: str, request_id: str, path: str) -> dict:
    repository = ProjectRepository(db)
    path = relative_path(path)
    existing = await repository.by_request(uid, request_id)
    if existing is None:
        await asyncio.to_thread(open_workdir, uid, path)
        try:
            async with db.begin_nested():
                project = await repository.create(
                    uid,
                    name,
                    request_id=request_id,
                    workdir_path=path,
                    directory_mode="linked",
                )
            return project_response(project)
        except IntegrityError:
            existing = await repository.by_request(uid, request_id)
            if existing is None:
                raise
    if existing.deleted_at is not None or existing.name != name or existing.workdir_path != path:
        raise ProjectConflict("项目请求号已用于其他创建操作")
    return project_response(existing)


async def create_task_project(db: AsyncSession, uid: str, naming_text: str) -> Project:
    project_id = uuid4()
    repository = ProjectRepository(db)
    reserved = await repository.reserved_tasks(uid)
    path = await asyncio.to_thread(allocate_task, uid, project_id, naming_text, reserved)
    return await repository.create(
        uid,
        "新对话",
        project_id=str(project_id),
        workdir_path=path,
        directory_mode="managed",
    )


async def update_project(db: AsyncSession, *, uid: str, project_id: str, fields: dict) -> dict:
    if not fields:
        raise ValueError("未提供可更新的项目字段")
    if any(value is None for value in fields.values()):
        raise ValueError("更新字段不能为 null")
    repository = ProjectRepository(db)
    project = await repository.require_for_user(uid, project_id, for_update=True)
    if project.directory_mode != "linked":
        raise LookupError("项目不存在")
    return project_response(await repository.update(project, fields))


async def delete_project(db: AsyncSession, *, uid: str, project_id: str) -> None:
    repository = ProjectRepository(db)
    project = await repository.require_for_user(uid, project_id, for_update=True)
    if project.directory_mode != "linked":
        raise LookupError("项目不存在")
    await repository.soft_delete(project)
