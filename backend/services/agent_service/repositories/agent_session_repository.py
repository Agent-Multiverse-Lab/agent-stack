from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, datetime

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.infrastructure.database.models import (
    AgentSession,
    AgentSessionRelation,
    Message,
    Project,
)


class AgentSessionRepository:
    """管理会话、可见范围与父子会话关系。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_top_level_for_user(
        self,
        *,
        uid: str,
        limit: int,
        query: str | None = None,
        before_activity_at: datetime | None = None,
        before_id: int | None = None,
        before_pinned_at: datetime | None = None,
        project_id: str | None = None,
        unassigned: bool = False,
        pinned: bool | None = None,
    ) -> list[tuple[AgentSession, datetime]]:
        """按最近活动时间倒序列出当前用户的顶层对话。"""
        if limit <= 0:
            raise ValueError("对话列表 limit 必须大于 0")
        if (before_activity_at is None) != (before_id is None):
            raise ValueError("对话列表游标字段不完整")

        message_activity = (
            select(
                Message.agent_session_id,
                func.max(Message.created_at).label("last_activity_at"),
            )
            .group_by(Message.agent_session_id)
            .subquery()
        )
        last_activity_at = func.coalesce(
            message_activity.c.last_activity_at,
            AgentSession.updated_at,
        ).label("last_activity_at")
        statement = (
            select(
                AgentSession,
                last_activity_at,
            )
            .outerjoin(
                message_activity,
                message_activity.c.agent_session_id == AgentSession.id,
            )
            .where(
                AgentSession.uid == uid,
                or_(AgentSession.tree_root_thread_id.is_(None), AgentSession.tree_root_thread_id == AgentSession.thread_id),
                ~exists(
                    select(AgentSessionRelation.id).where(
                        AgentSessionRelation.child_agent_session_id
                        == AgentSession.id,
                        AgentSessionRelation.uid == uid,
                        AgentSessionRelation.deleted_at.is_(None),
                    )
                ),
                AgentSession.deleted_at.is_(None),
            )
        )

        if project_id is not None:
            statement = statement.where(AgentSession.project_id == project_id)
        if unassigned:
            # 历史列表包含隐式项目和旧版无项目记录，显式项目下的会话不重复显示。
            statement = statement.where(~exists().where(
                Project.project_id == AgentSession.project_id, Project.uid == uid,
                Project.deleted_at.is_(None), Project.selection_status == "selectable",
            ))
        if pinned is not None:
            statement = statement.where(
                AgentSession.pinned_at.is_not(None) if pinned else AgentSession.pinned_at.is_(None)
            )
        if query is not None:
            pattern = f"%{query}%"
            statement = statement.where(AgentSession.title.ilike(pattern))
        if before_activity_at is not None and before_id is not None:
            activity_after = or_(
                last_activity_at < before_activity_at,
                and_(last_activity_at == before_activity_at, AgentSession.id < before_id),
            )
            if before_pinned_at is None:
                statement = statement.where(AgentSession.pinned_at.is_(None), activity_after)
            else:
                statement = statement.where(or_(
                    AgentSession.pinned_at.is_(None),
                    AgentSession.pinned_at < before_pinned_at,
                    and_(AgentSession.pinned_at == before_pinned_at, activity_after),
                ))

        result = await self.session.execute(
            statement.order_by(
                AgentSession.pinned_at.desc().nulls_last(),
                last_activity_at.desc(),
                AgentSession.id.desc(),
            ).limit(limit)
        )
        return [
            (row[0], row[1])
            for row in result.all()
        ]

    @staticmethod
    def visible_root(uid: str):
        """限定本人未删除的顶层会话，排除仍有父关系的旧记录。"""
        edge = aliased(AgentSessionRelation)
        return and_(
            AgentSession.uid == uid, AgentSession.deleted_at.is_(None),
            or_(AgentSession.tree_root_thread_id.is_(None), AgentSession.tree_root_thread_id == AgentSession.thread_id),
            ~exists(select(edge.id).where(
                edge.child_agent_session_id == AgentSession.id, edge.deleted_at.is_(None),
            )),
        )

    @staticmethod
    def accessible_sessions(uid: str, *, root_thread_id: str | None = None):
        """从指定树根或全部可见根出发，沿同用户的有效关系查找会话。"""
        edge = aliased(AgentSessionRelation)
        tree = select(
            AgentSession.id, AgentSession.thread_id.label("root_id"),
        ).where(AgentSessionRepository.visible_root(uid))
        if root_thread_id is not None:
            tree = tree.where(AgentSession.thread_id == root_thread_id)
        tree = tree.cte("accessible_sessions", recursive=True)
        child = aliased(AgentSession)
        tree = tree.union(
            select(child.id, tree.c.root_id)
            .select_from(tree)
            .join(edge, edge.parent_agent_session_id == tree.c.id)
            .join(child, child.id == edge.child_agent_session_id)
            .where(
                edge.uid == uid, edge.deleted_at.is_(None), child.uid == uid, child.deleted_at.is_(None),
                child.tree_root_thread_id == tree.c.root_id,
            )
        )
        return select(AgentSession).join(tree, tree.c.id == AgentSession.id)

    async def get_top_level_for_user(
        self,
        *,
        uid: str,
        thread_id: str,
        for_update: bool = False,
    ) -> AgentSession | None:
        """更新会话默认配置时，锁定并重新加载当前用户的顶层会话。"""
        statement = (
            select(AgentSession)
            .where(
                AgentSession.uid == uid,
                AgentSession.thread_id == thread_id,
                or_(AgentSession.tree_root_thread_id.is_(None), AgentSession.tree_root_thread_id == AgentSession.thread_id),
                ~exists(
                    select(AgentSessionRelation.id).where(
                        AgentSessionRelation.child_agent_session_id
                        == AgentSession.id,
                        AgentSessionRelation.uid == uid,
                        AgentSessionRelation.deleted_at.is_(None),
                    )
                ),
                AgentSession.deleted_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_agent_session_by_id(
        self,
        agent_session_id: int | str,
    ) -> AgentSession | None:
        """按内部 ID 读取未删除的对话。"""
        result = await self.session.execute(
            select(AgentSession)
            .where(
                AgentSession.id == int(agent_session_id),
                AgentSession.deleted_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_agent_session_by_thread_id_for_user(
        self,
        thread_id: str,
        user_id: str,
        *,
        for_update: bool = False,
    ) -> AgentSession | None:
        """按用户和 Thread ID 读取任意层级的未删除对话。"""
        statement = select(AgentSession).where(
            AgentSession.thread_id == thread_id,
            AgentSession.uid == str(user_id),
            AgentSession.deleted_at.is_(None),
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def list_tree_for_user(
        self,
        *,
        root_agent_session_id: int,
        uid: str,
        for_update: bool = False,
    ) -> list[AgentSession]:
        """读取当前用户未删除的根对话及所有内部子对话。"""
        tree = (
            select(AgentSession.id)
            .where(
                AgentSession.id == root_agent_session_id,
                AgentSession.uid == uid,
                AgentSession.deleted_at.is_(None),
            )
            .cte("agent_session_tree", recursive=True)
        )
        child = aliased(AgentSession)
        relation = aliased(AgentSessionRelation)
        tree = tree.union(
            select(child.id)
            .join(
                relation,
                relation.child_agent_session_id == child.id,
            )
            .where(
                relation.parent_agent_session_id == tree.c.id,
                relation.uid == uid,
                relation.deleted_at.is_(None),
                child.uid == uid,
                child.deleted_at.is_(None),
            )
        )
        query = select(AgentSession).join(tree, AgentSession.id == tree.c.id).order_by(AgentSession.id)
        if not for_update:
            return list((await self.session.execute(query)).scalars())
        # 新子会话必须先锁父会话。等待已有事务提交后再读一次，覆盖同时提交的分支。
        locked = set()
        while True:
            rows = await self.session.execute(query.with_for_update(of=AgentSession).execution_options(populate_existing=True))
            members = list(rows.scalars())
            ids = {item.id for item in members}
            if ids.issubset(locked):
                return members
            locked.update(ids)

    async def create_agent_session(
        self,
        uid: str,
        thread_id: str,
        agent_slug: str,
        title: str | None = None,
        agent_session_metadata: dict | None = None,
        project_id: str | None = None,
        *,
        workdir_path: str | None = None,
        tree_root_thread_id: str | None = None,
        cooperation_name: str = "root",
        cooperation_path: str = "/root",
        config_snapshot: dict,
    ) -> AgentSession:
        """创建对话并刷新数据库生成字段。"""
        agent_session = AgentSession(
            uid=uid,
            thread_id=thread_id,
            agent_id=agent_slug,
            title=title or "",
            tree_root_thread_id=tree_root_thread_id or thread_id,
            cooperation_name=cooperation_name,
            cooperation_path=cooperation_path,
            config_snapshot=deepcopy(config_snapshot),
            workdir_path=workdir_path,
            agent_session_metadata=dict(agent_session_metadata or {}),
            project_id=project_id,
        )
        self.session.add(agent_session)
        await self.session.flush()
        return agent_session

    async def create_session_relation(
        self,
        *,
        uid: str,
        parent_agent_session: AgentSession,
        child_agent_session: AgentSession,
        created_by_run_id: str,
    ) -> AgentSessionRelation:
        """创建父子 Agent 会话关系，并验证双方属于同一用户。"""
        normalized_uid = str(uid)
        if str(parent_agent_session.uid) != normalized_uid:
            raise ValueError("父会话不属于当前用户")
        if str(child_agent_session.uid) != normalized_uid:
            raise ValueError("子会话不属于当前用户")
        if int(parent_agent_session.id) == int(child_agent_session.id):
            raise ValueError("父子会话不能相同")

        relation = AgentSessionRelation(
            uid=normalized_uid,
            parent_agent_session_id=int(parent_agent_session.id),
            child_agent_session_id=int(child_agent_session.id),
            created_by_run_id=created_by_run_id,
        )
        self.session.add(relation)
        await self.session.flush()
        return relation

    async def update_agent_session(
        self,
        agent_session: AgentSession,
        *,
        title: str,
        agent_session_metadata: dict,
        organization: dict | None = None,
        config_snapshot: dict | None = None,
    ) -> AgentSession:
        """更新允许修改的对话字段。"""
        agent_session.title = title
        agent_session.agent_session_metadata = dict(agent_session_metadata)
        if config_snapshot is not None:
            agent_session.config_snapshot = deepcopy(config_snapshot)
        if organization is not None and "pinned" in organization:
            agent_session.pinned_at = datetime.now(UTC) if organization["pinned"] else None
        agent_session.updated_at = datetime.now(UTC)
        await self.session.flush()
        return agent_session

    async def soft_delete_tree(
        self,
        *,
        agent_session_ids: Sequence[int],
        uid: str,
    ) -> None:
        """将当前用户的一组根子对话标记为已删除。"""
        if not agent_session_ids:
            return

        deleted_at = datetime.now(UTC)
        await self.session.execute(
            update(AgentSession)
            .where(
                AgentSession.id.in_(agent_session_ids),
                AgentSession.uid == uid,
                AgentSession.deleted_at.is_(None),
            )
            .values(
                deleted_at=deleted_at,
                updated_at=deleted_at,
            )
        )
        await self.session.execute(
            update(AgentSessionRelation)
            .where(
                AgentSessionRelation.uid == uid,
                AgentSessionRelation.deleted_at.is_(None),
                or_(
                    AgentSessionRelation.parent_agent_session_id.in_(agent_session_ids),
                    AgentSessionRelation.child_agent_session_id.in_(agent_session_ids),
                ),
            )
            .values(deleted_at=deleted_at)
        )
        await self.session.flush()
