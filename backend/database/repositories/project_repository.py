from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import AgentRunRequest, AgentSession, AgentTurn, Project


class ProjectRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_for_user(self, uid: str) -> list[Project]:
        result = await self.session.execute(
            select(Project).where(Project.uid == uid, Project.deleted_at.is_(None), Project.directory_mode == "linked").order_by(Project.pinned_at.desc().nulls_last(), Project.updated_at.desc(), Project.id.desc())
        )
        return list(result.scalars().all())

    async def require_for_user(self, uid: str, project_id: str, *, for_update: bool = False) -> Project:
        statement = select(Project).where(
            Project.project_id == project_id,
            Project.uid == uid,
            Project.deleted_at.is_(None),
        )
        if for_update:
            # 绑定与删除持有同一 Project 行锁，避免删除事务漏掉并发新增的归属。
            statement = statement.with_for_update().execution_options(populate_existing=True)
        project = (await self.session.execute(statement)).scalar_one_or_none()
        if project is None:
            raise LookupError("项目不存在或已删除")
        return project

    async def reserved_tasks(self, uid: str) -> set[str]:
        result = await self.session.execute(
            select(Project.workdir_path).where(
                Project.uid == uid,
                Project.workdir_path.like("agents/tasks/%"),
            )
        )
        return set(result.scalars())

    async def by_request(self, uid: str, request_id: str) -> Project | None:
        return await self.session.scalar(select(Project).where(Project.uid == uid, Project.request_id == request_id))

    async def create(
        self,
        uid: str,
        name: str,
        *,
        workdir_path: str,
        directory_mode: str,
        project_id: str | None = None,
        request_id: str | None = None,
    ) -> Project:
        project = Project(
            uid=uid,
            name=name,
            project_id=project_id or str(uuid4()),
            request_id=request_id,
            directory_mode=directory_mode,
            workdir_path=workdir_path,
        )
        self.session.add(project)
        await self.session.flush()
        return project

    async def update(self, project: Project, fields: dict) -> Project:
        if "name" in fields:
            project.name = fields["name"]
        if "pinned" in fields:
            project.pinned_at = datetime.now(UTC) if fields["pinned"] else None
        project.updated_at = datetime.now(UTC)
        await self.session.flush()
        return project

    async def soft_delete(self, project: Project) -> None:
        sessions = select(AgentSession).where(
            AgentSession.uid == project.uid,
            AgentSession.project_id == project.project_id,
            AgentSession.deleted_at.is_(None),
        )
        rows = (await self.session.execute(sessions.order_by(AgentSession.id).with_for_update())).scalars().all()
        if rows:
            active = await self.session.scalar(
                select(AgentTurn.id)
                .where(
                    AgentTurn.agent_session_id.in_([s.id for s in rows]),
                    AgentTurn.finished_at.is_(None),
                )
                .limit(1)
            )
            queued = await self.session.scalar(
                select(AgentRunRequest.request_id)
                .where(
                    AgentRunRequest.uid == project.uid,
                    AgentRunRequest.thread_id.in_([s.thread_id for s in rows]),
                    AgentRunRequest.status == "queued",
                )
                .limit(1)
            )
            if active or queued:
                raise ValueError("项目仍有进行中或排队的任务")
        project.deleted_at = project.updated_at = datetime.now(UTC)
        await self.session.execute(update(AgentSession).where(AgentSession.id.in_([s.id for s in rows])).values(deleted_at=project.deleted_at))
        await self.session.flush()
