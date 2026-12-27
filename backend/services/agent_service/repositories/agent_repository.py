from copy import deepcopy

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import Agent
from backend.services.agent_service.library import AgentLibrary


class AgentRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_slug(self, slug: str, *, for_update: bool = False) -> Agent | None:
        query = select(Agent).where(Agent.slug == slug)
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def ensure_agent(
        self,
        *,
        definition: AgentLibrary,
    ) -> None:
        """按预设补齐缺失的 Agent，已有 slug 的记录保持原样。"""
        await self.insert_agent(definition=definition, enabled=True)

    async def insert_agent(self, *, definition: AgentLibrary, enabled: bool) -> bool:
        """原子新增全局角色，冲突时保留原记录并返回 False。"""
        agent_config = deepcopy(definition.context)
        values = {
            "backend_id": definition.backend_id,
            "name": definition.name,
            "description": definition.description,
            "agent_config": agent_config,
            "internal_only": definition.internal_only,
        }
        statement = insert(Agent).values(slug=definition.slug, enabled=enabled, **values)
        statement = statement.on_conflict_do_nothing(index_elements=[Agent.slug])
        result = await self.session.execute(statement.returning(Agent.slug))
        return result.scalar_one_or_none() is not None

    async def list_agents(self, *, public_only: bool = False, include_disabled: bool = False) -> list[Agent]:
        """公开会话过滤内部配置。协作可使用所有启用的 Agent。"""
        query = select(Agent).order_by(Agent.slug)
        if public_only:
            query = query.where(Agent.internal_only.is_(False))
        if not include_disabled:
            query = query.where(Agent.enabled.is_(True))
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def update_agent(
        self,
        slug: str,
        *,
        name: str | None = None,
        description: str | None = None,
        enabled: bool | None = None,
    ) -> Agent | None:
        """更新基础字段，调用方负责提交事务。"""
        agent = await self.get_by_slug(slug)
        if agent is None:
            return None
        if name is not None:
            agent.name = name
        if description is not None:
            agent.description = description
        if enabled is not None:
            agent.enabled = enabled
        return agent

    async def get_by_slug_for_run_type(
        self,
        slug: str,
        run_type: str = "chat",
    ) -> Agent | None:
        """run_type 表示调用来源。只有新建公开对话需要检查 internal_only。"""
        if run_type not in {"chat", "resume", "subagent"}:
            return None
        agent = await self.get_by_slug(slug)
        if agent is None or not agent.enabled or (run_type == "chat" and agent.internal_only):
            return None
        return agent
