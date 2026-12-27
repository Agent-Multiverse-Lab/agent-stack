from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentSession, AgentSessionRelation, Project


class ProjectRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_for_user(self, uid: str) -> list[Project]:
        result = await self.session.execute(
            select(Project).where(Project.uid == uid, Project.deleted_at.is_(None), Project.selection_status == "selectable")
            .order_by(Project.pinned_at.desc().nulls_last(), Project.updated_at.desc(), Project.id.desc())
        )
        return list(result.scalars().all())

    async def history_candidates(self, uid: str, query: str, offset: int, limit: int) -> list[dict]:
        # 先搜索本人可见的顶层对话，再按实际目录去重并分页。
        order = (AgentSession.updated_at.desc(), AgentSession.id.desc())
        statement = select(
            AgentSession.id, AgentSession.thread_id, AgentSession.title, AgentSession.agent_id,
            AgentSession.workdir_path, AgentSession.updated_at,
            func.row_number().over(partition_by=AgentSession.workdir_path, order_by=order).label("rank"),
        ).join(Project, Project.project_id == AgentSession.project_id).where(
            AgentSession.uid == uid, AgentSession.deleted_at.is_(None), AgentSession.workdir_path.is_not(None),
            Project.uid == uid, Project.deleted_at.is_(None),
            or_(AgentSession.tree_root_thread_id.is_(None), AgentSession.tree_root_thread_id == AgentSession.thread_id),
            ~exists().where(
                AgentSessionRelation.uid == uid, AgentSessionRelation.deleted_at.is_(None),
                AgentSessionRelation.child_agent_session_id == AgentSession.id,
            ),
        )
        if query:
            statement = statement.where(or_(
                AgentSession.title.icontains(query, autoescape=True), AgentSession.agent_id.icontains(query, autoescape=True),
            ))
        ranked = statement.subquery().c
        rows = await self.session.execute(
            select(ranked.thread_id, ranked.title, ranked.agent_id, ranked.workdir_path, ranked.updated_at)
            .where(ranked.rank == 1).order_by(ranked.updated_at.desc(), ranked.id.desc()).offset(offset).limit(limit)
        )
        return [dict(row) for row in rows.mappings()]

    async def require_for_user(self, uid: str, project_id: str, *, for_update: bool = False, selectable_only: bool = True) -> Project:
        statement = select(Project).where(
            Project.project_id == project_id, Project.uid == uid, Project.deleted_at.is_(None),
        )
        if selectable_only:
            statement = statement.where(Project.selection_status == "selectable")
        if for_update:
            # 绑定与删除持有同一 Project 行锁，避免删除事务漏掉并发新增的归属。
            statement = statement.with_for_update().execution_options(populate_existing=True)
        project = (await self.session.execute(statement)).scalar_one_or_none()
        if project is None:
            raise LookupError("项目不存在或已删除")
        return project

    async def create(
        self, uid: str, name: str, *, project_id: str | None = None, workdir_path: str | None = None,
        managed: bool = False, selection_status: str = "selectable",
    ) -> Project:
        project = Project(
            uid=uid, name=name, managed=managed, workdir_path=workdir_path,
            project_id=project_id or str(uuid4()), selection_status=selection_status,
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
        project.deleted_at = project.updated_at = datetime.now(UTC)
        await self.session.flush()
