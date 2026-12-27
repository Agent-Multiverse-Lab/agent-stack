"""清理责任保存在 Run 上。只有持有 Docker 接口的沙箱服务能确认释放。"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database.session import session_context
from backend.sandbox.client import enqueue_sandbox_release
from backend.services.agent_service.repositories import AgentRunRepository

logger = logging.getLogger(__name__)


async def has_pending_cleanup(db: AsyncSession, thread_id: str) -> bool:
    return await AgentRunRepository(db).has_pending_cleanup(thread_id)


async def reconcile_pending_runtime_cleanups() -> int:
    """原通知可能在提交后丢失。重复投递不会代替沙箱的清理确认。"""
    if config.sandbox_provider != "docker":
        return 0
    async with session_context() as db:
        pending = await AgentRunRepository(db).runtime_cleanup_ids()
    failures = 0
    for run_id in pending:
        try:
            if not await enqueue_sandbox_release(run_id):
                failures += 1
        except Exception:
            failures += 1
            logger.exception("沙箱回收通知失败：run_id=%s", run_id)
    if failures:
        raise RuntimeError(f"未能投递 {failures} 条沙箱回收通知")
    return len(pending)
