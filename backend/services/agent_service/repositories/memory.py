"""个人记忆只归属有效账户，Agent 访问另需当前顶层会话和执行租约。"""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentSession, User, UserMemory
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.repositories import AgentRunExecutionRepository, AgentRunRepository, AgentSessionRepository
from backend.services.agent_service.repositories.agent_run_execution_repository import as_utc


async def is_memory_enabled(db: AsyncSession, uid: str) -> bool:
    """只查本人开关，不向历史工具加载记忆正文。"""
    return bool(await db.scalar(
        select(func.coalesce(UserMemory.enable_memory, True))
        .select_from(User)
        .outerjoin(UserMemory, UserMemory.uid == User.uid)
        .where(User.uid == uid, User.is_active.is_(True))
    ))


async def account_memory(db: AsyncSession, uid: str, *, lock: bool = False) -> UserMemory:
    """锁定账户后再读最新版本，序列化同一用户的首次写入、纠正和设置修改。"""
    if lock:
        await _lock_account(db, uid)
    memory = await _read(db, uid, enabled_only=False)
    if memory is None:
        raise PermissionError("账户不可用")
    return memory


async def run_memory(db: AsyncSession, context: BaseContext, *, lock: bool = False) -> UserMemory | None:
    """写入时沿用 Run → execution 锁序，在持锁期间复核租约并保存。"""
    if not all(getattr(context, key, None) for key in ("uid", "thread_id", "run_id", "worker_id", "request_id")):
        return None
    if lock:
        try:
            await _lock_account(db, context.uid)
        except PermissionError:
            return None
        # 与取消、归档共用会话 → Run 的锁序，防止查过归属后会话被删除。
        await db.scalar(
            select(AgentSession.id)
            .where(AgentSession.uid == context.uid, AgentSession.thread_id == context.thread_id)
            .with_for_update(read=True)
        )
    root = await AgentSessionRepository(db).get_top_level_for_user(uid=context.uid, thread_id=context.thread_id)
    if root is None or root.cooperation_stopped:
        return None
    run = await AgentRunRepository(db).get_run(context.run_id, for_update=lock)
    if (
        run is None or run.uid != context.uid or run.agent_session_id != root.id
        or run.agent_id != root.agent_id or run.thread_id != context.thread_id or run.request_id != context.request_id
        or run.worker_id != context.worker_id or run.agent_status != "running"
        or run.run_type not in {"chat", "resume"}
    ):
        return None
    execution = await AgentRunExecutionRepository(db).get_active_execution(
        context.run_id, worker_id=context.worker_id, for_update=lock,
    )
    now = datetime.now(UTC)
    if (
        execution is None or execution.status != "running" or execution.lease_expires_at is None
        or as_utc(execution.lease_expires_at) <= now
        or run.lease_expires_at is None or as_utc(run.lease_expires_at) <= now
    ):
        return None
    return await _read(db, context.uid, enabled_only=True)


async def _lock_account(db: AsyncSession, uid: str) -> None:
    account = select(User.uid).where(User.uid == uid, User.is_active.is_(True)).with_for_update()
    if not await db.scalar(account):
        raise PermissionError("账户不可用")


async def _read(db: AsyncSession, uid: str, *, enabled_only: bool) -> UserMemory | None:
    """在 SQL 层过滤无权读取的正文，缺省记录只为有效账户生成。"""
    query = (
        select(User.uid, UserMemory)
        .outerjoin(UserMemory, UserMemory.uid == User.uid)
        .where(User.uid == uid, User.is_active.is_(True))
        .execution_options(populate_existing=True)
    )
    if enabled_only:
        query = query.where(UserMemory.enable_memory.is_not(False))
    row = (await db.execute(query)).one_or_none()
    if row is None:
        return None
    return row[1] or UserMemory(uid=uid, enable_memory=True, content="", revision=0)
