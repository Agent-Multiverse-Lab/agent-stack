"""API 与 Worker 共用同一份限制，避免跨进程缓存失效。"""

from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database.models import CooperationSettings


@dataclass(frozen=True, slots=True)
class CooperationLimits:
    max_cooperation_depth: int
    max_cooperation_concurrency: int
    overridden: bool


async def get_cooperation_limits(db: AsyncSession) -> CooperationLimits:
    result = await db.execute(select(
        CooperationSettings.max_cooperation_depth,
        CooperationSettings.max_cooperation_concurrency,
    ).where(CooperationSettings.id == 1))
    row = result.one_or_none()
    if row is None:
        return CooperationLimits(config.max_cooperation_depth, config.max_cooperation_concurrency, False)
    return CooperationLimits(row.max_cooperation_depth, row.max_cooperation_concurrency, True)


async def save_cooperation_limits(
    db: AsyncSession, *, max_cooperation_depth: int, max_cooperation_concurrency: int,
) -> None:
    values = {
        "max_cooperation_depth": max_cooperation_depth,
        "max_cooperation_concurrency": max_cooperation_concurrency,
    }
    statement = insert(CooperationSettings).values(id=1, **values)
    await db.execute(statement.on_conflict_do_update(index_elements=[CooperationSettings.id], set_=values))


async def reset_cooperation_limits(db: AsyncSession) -> None:
    await db.execute(delete(CooperationSettings).where(CooperationSettings.id == 1))
