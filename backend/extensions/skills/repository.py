"""Skill、Agent 关联和安装草稿的 SQL 操作。事务由调用方管理。"""

from datetime import datetime

from sqlalchemy import and_, delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from backend.database.models import Agent, Skill, SkillInstallDraft


class SkillRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def agents(self, slugs: list[str]) -> list[Agent]:
        rows = await self.db.execute(select(Agent).where(Agent.slug.in_(slugs)).order_by(Agent.slug))
        agents = list(rows.scalars())
        if len(agents) != len(slugs):
            raise ValueError("Agent 不存在或重复")
        return agents

    async def expire_drafts(self, now: datetime) -> None:
        await self.db.execute(
            delete(SkillInstallDraft)
            .where(SkillInstallDraft.expires_at <= now)
            .execution_options(synchronize_session=False)
        )

    async def draft(self, uid: str, draft_id: str) -> SkillInstallDraft | None:
        rows = await self.db.execute(
            select(SkillInstallDraft)
            .where(SkillInstallDraft.id == draft_id, SkillInstallDraft.uid == uid)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return rows.scalar_one_or_none()

    async def get(self, slug: str, *, write: bool) -> Skill | None:
        result = await self.db.execute(
            select(Skill)
            .options(selectinload(Skill.agents))
            .where(Skill.slug == slug)
            .with_for_update(read=not write)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def lock_view(self, uid: str, agent_slug: str) -> None:
        # 在查询前排队，避免较早读出的空集覆盖刚完成的新安装投影。
        if self.db.get_bind().dialect.name == "postgresql":
            await self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                {"scope": f"skill-view:{uid}:{agent_slug}"},
            )

    async def load_packages(self, ids: list[int]) -> dict[str, tuple[str, dict[str, str]]]:
        """共享锁内只加载已授权且尚未缓存的包，避免每个 Run 读取全部附件。"""
        if not ids:
            return {}
        rows = await self.db.execute(select(Skill.slug, Skill.instruction, Skill.skill_assets).where(Skill.id.in_(ids)))
        return {slug: (content, assets) for slug, content, assets in rows}

    async def list_for_user(self, uid: str, *, agent_slug: str | None = None, runtime: bool = False) -> list[Skill]:
        query = (
            select(Skill)
            .where(or_(and_(Skill.visibility == "private", Skill.uid == uid), Skill.visibility == "shared"))
            .options(selectinload(Skill.agents))
            .order_by(Skill.slug)
            .execution_options(populate_existing=True)
        )
        if agent_slug is not None:
            query = query.where(Skill.agents.any(Agent.slug == agent_slug))
        if runtime:
            query = query.where(Skill.enabled.is_(True)).with_for_update(read=True)
        query = query.options(defer(Skill.instruction), defer(Skill.skill_assets))
        rows = await self.db.execute(query)
        return list(rows.scalars())
