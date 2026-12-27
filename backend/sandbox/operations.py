"""API 不持有沙箱签名密钥。由沙箱服务一次性领取限时的固定操作。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database import AgentRun, User, get_session_maker
from backend.services.agent_service.models.sandbox_settings import SandboxOperation
from backend.services.agent_service.repositories.sandbox_settings import get_limits

if TYPE_CHECKING:
    from backend.sandbox.providers.cube.provider_service import SandboxProviderService

logger = logging.getLogger(__name__)
ACTIVE_STATES = ("pending", "running", "cancel_requested")


async def busy(db: AsyncSession, uid: str) -> bool:
    """即使会话已隐藏，也不能在执行或清理时删除环境。"""
    pending = or_(AgentRun.agent_status.in_(ACTIVE_STATES), AgentRun.runtime_cleanup_pending.is_(True))
    return bool(await db.scalar(select(AgentRun.id).where(AgentRun.uid == uid, pending).limit(1)))


async def request_operation(uid: str, action: Literal["status", "rebuild", "disk"], generation: str | None = None) -> dict:
    """独立短事务提交请求并按请求编号取回结果，等待期间释放连接。"""
    sessions = get_session_maker()
    now = datetime.now(UTC)
    seconds = 6 if action == "status" else 20
    request_id = uuid4().hex
    values = dict(
        request_id=request_id,
        action=action,
        generation=generation,
        claimed=False,
        expires_at=now + timedelta(seconds=seconds),
        result=None,
    )
    statement = (
        insert(SandboxOperation)
        .values(uid=uid, **values)
        .on_conflict_do_update(
            index_elements=[SandboxOperation.uid],
            set_=values,
            where=or_(SandboxOperation.expires_at <= now, SandboxOperation.result.is_not(None)),
        )
        .returning(SandboxOperation.request_id)
    )
    async with sessions.begin() as db:
        if not await db.scalar(statement):
            raise BlockingIOError("Sandbox operation pending")

    current = select(SandboxOperation.result).where(SandboxOperation.uid == uid, SandboxOperation.request_id == request_id)
    async with asyncio.timeout(seconds):
        while True:
            await asyncio.sleep(0.25)
            async with sessions() as db:
                row = (await db.execute(current)).one_or_none()
            if row is None:
                raise BlockingIOError("Sandbox operation superseded")
            if row.result is None:
                continue
            if row.result.get("error") == "busy":
                raise BlockingIOError("Sandbox busy or replaced")
            if "error" in row.result:
                raise RuntimeError("Sandbox unavailable")
            return row.result


async def consume_operation(provider: "SandboxProviderService", locks) -> bool:
    """领取提交后才访问 Cube。进程中断时请求过期，绝不自动重放删除。"""
    sessions = get_session_maker()
    async with sessions.begin() as db:
        pending = select(SandboxOperation).where(SandboxOperation.claimed.is_(False), SandboxOperation.expires_at > datetime.now(UTC))
        operation = await db.scalar(pending.order_by(SandboxOperation.expires_at).limit(1).with_for_update(skip_locked=True))
        if operation is None:
            return False
        operation.claimed = True

    uid = operation.uid
    try:
        async with sessions() as db:
            if not await db.scalar(select(User.is_active).where(User.uid == uid)):
                raise PermissionError("Account inactive")
            limits = await get_limits(db, uid)
            if operation.action != "status" and await busy(db, uid):
                raise BlockingIOError("Sandbox busy")
        if operation.action == "status":
            result = {"instances": await asyncio.to_thread(provider.user_environments, uid)}
        elif operation.action in {"disk", "rebuild"} and operation.generation and limits.idle_seconds is not None:
            lock = locks.setdefault(uid, asyncio.Lock())
            if lock.locked():
                raise BlockingIOError("Sandbox busy")
            async with lock:
                result = await asyncio.to_thread(
                    provider.manage_environment,
                    uid,
                    operation.generation,
                    operation.action,
                    limits.idle_seconds,
                    operation.expires_at.replace(tzinfo=UTC).timestamp(),
                )
        else:
            raise ValueError("Invalid sandbox operation")
    except (BlockingIOError, LookupError):
        result = {"error": "busy"}
    except Exception as exc:
        logger.warning("Sandbox operation failed: %s", type(exc).__name__)
        result = {"error": "unavailable"}

    async with sessions.begin() as db:
        current = update(SandboxOperation).where(SandboxOperation.uid == uid, SandboxOperation.request_id == operation.request_id)
        await db.execute(current.values(result=result))
    return True


async def serve_operations(provider: "SandboxProviderService", locks) -> None:
    while True:
        try:
            if await consume_operation(provider, locks):
                continue
        except Exception as exc:
            logger.warning("Sandbox operation queue unavailable: %s", type(exc).__name__)
        await asyncio.sleep(1)
