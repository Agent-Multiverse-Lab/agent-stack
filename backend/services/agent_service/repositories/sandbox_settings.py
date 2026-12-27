"""API 与命令执行端各自读取部署上限，旧偏好不能放宽管理员的新限制。"""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.services.agent_service.models.sandbox_settings import SandboxSettings


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    provider: Literal["cube", "docker"]
    execute_seconds: int
    idle_seconds: int | None
    max_execute_seconds: int
    max_idle_seconds: int | None
    overridden: bool


def effective_limits(settings: SandboxSettings | None) -> SandboxLimits:
    """Cube 的休眠期限须覆盖所有并发执行的命令及 SDK 收尾时间。"""
    execute = config.sandbox_execute_timeout_seconds
    idle = config.sandbox_idle_timeout_seconds if config.sandbox_provider == "cube" else None
    return SandboxLimits(
        provider=config.sandbox_provider,
        execute_seconds=min(settings.execute_seconds, execute) if settings else execute,
        idle_seconds=min(idle, max(execute + 11, settings.idle_seconds)) if idle and settings and settings.idle_seconds else idle,
        max_execute_seconds=execute,
        max_idle_seconds=idle,
        overridden=settings is not None,
    )


async def get_limits(db: AsyncSession, uid: str) -> SandboxLimits:
    return effective_limits(await db.scalar(select(SandboxSettings).where(SandboxSettings.uid == uid)))


async def save_limits(db: AsyncSession, uid: str, execute_seconds: int, idle_seconds: int | None) -> SandboxLimits:
    if not 1 <= execute_seconds <= config.sandbox_execute_timeout_seconds:
        raise ValueError("命令超时超过部署限制")
    if config.sandbox_provider == "cube":
        if idle_seconds is None or not config.sandbox_execute_timeout_seconds + 10 < idle_seconds <= config.sandbox_idle_timeout_seconds:
            raise ValueError("休眠时间必须覆盖命令和清理时间，且不能超过部署限制")
    elif idle_seconds is not None:
        raise ValueError("临时容器不支持休眠设置")

    values = {"execute_seconds": execute_seconds, "idle_seconds": idle_seconds}
    statement = insert(SandboxSettings).values(uid=uid, **values)
    await db.execute(statement.on_conflict_do_update(index_elements=[SandboxSettings.uid], set_=values))
    return await get_limits(db, uid)


async def reset_limits(db: AsyncSession, uid: str) -> SandboxLimits:
    await db.execute(delete(SandboxSettings).where(SandboxSettings.uid == uid))
    return effective_limits(None)
