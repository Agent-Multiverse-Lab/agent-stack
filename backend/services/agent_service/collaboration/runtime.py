"""用户显式停止整棵协作树，继续操作仅消费仍在排队的输入。"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentSession
from backend.infrastructure.database.session import session_context
from backend.infrastructure.observability import logger
from backend.infrastructure.queue.agent_runs import publish_agent_run_cancel_signal
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.event_types import AgentSessionCommandType
from backend.services.agent_service.execution.scheduler import dispatch_head_in_transaction, enqueue_committed_run
from backend.services.agent_service.repositories import AgentRunRepository
from backend.services.agent_service.repositories.cooperation_runtime import (
    active_run_ids,
    is_tree_stopped,
    lock_tree,
    pending_queues,
    require_tree_running,
    stopped_roots,
    tree_cleanup_pending,
)
from backend.services.agent_service.repositories.input_receipt import AgentInputReceiptRepository

__all__ = ["control_tree", "is_tree_stopped", "require_tree_running"]


async def _stop_members(db, uid, members) -> list[str]:
    pending = await pending_queues(db, uid, members)
    for member in members:
        member.queue_paused = member.thread_id in pending
    runs = AgentRunRepository(db)
    now = datetime.now(UTC)
    signals = []
    for run_id in await active_run_ids(db, uid, members):
        signal = await runs.stop_tree_run(run_id, current_time=now)
        if signal:
            signals.append(signal)
    return signals


async def _notify(signals: list[str]) -> None:
    for run_id in signals:
        try:
            await publish_agent_run_cancel_signal(run_id)
        except Exception:
            logger.exception("整树停止信号发送失败，Worker 将检查持久取消状态：run_id=%s", run_id)


async def reconcile_stopped_trees() -> int:
    """复查根状态，避免旧停止快照撤销已经提交的继续命令。"""
    async with session_context() as db:
        roots = await stopped_roots(db)
    failures = 0
    for uid, thread_id in roots:
        try:
            async with session_context() as db:
                root, members = await lock_tree(db, uid, thread_id)
                if not root.cooperation_stopped:
                    continue
                signals = await _stop_members(db, uid, members)
            await _notify(signals)
        except Exception:
            failures += 1
            logger.exception("未能恢复停止中的协作树：thread_id=%s", thread_id)
    if failures:
        raise RuntimeError(f"{failures} 棵协作树未能停止")
    return len(roots)


async def _resume_tree(db: AsyncSession, root: AgentSession, members: list[AgentSession]) -> None:
    """持有整树锁时复核停止状态，所有执行和清理均已结束才允许恢复。"""
    if not root.cooperation_stopped:
        return
    if await active_run_ids(db, root.uid, members) or await tree_cleanup_pending(db, members):
        raise AgentRunConflictError("仍在停止协作任务，清理完成后才能继续队列")
    root.cooperation_stopped = False
    await db.flush()


async def resume_user_queue(
    db: AsyncSession, target: AgentSession, tree: tuple[AgentSession, list[AgentSession]] | None,
) -> bool:
    """仅在新用户命令的事务内解除目标队列的整树暂停。重放不再次恢复。"""
    if tree is None:
        # 前置探测与取得会话锁之间可能刚提交停止操作，此时拒绝本次请求。
        await require_tree_running(db, target)
    else:
        await _resume_tree(db, *tree)
    paused = target.queue_paused
    target.queue_paused = False
    return paused


async def control_tree(
    db: AsyncSession, *, uid: str, thread_id: str, stopped: bool, idempotency_key: str,
) -> dict:
    """状态、取消或出队和回执在同一事务中结算。重放不改变后续的停止意图。"""
    if not idempotency_key:
        raise ValueError("必须提供 Idempotency-Key")
    signals = []
    ready = []
    try:
        root, members = await lock_tree(db, uid, thread_id)
        event_type = AgentSessionCommandType.TREE_STOP if stopped else AgentSessionCommandType.TREE_CONTINUE
        receipt, replay = await AgentInputReceiptRepository(db).accept_locked(
            uid, thread_id, idempotency_key, event_type, {"root": root.thread_id},
        )
        if replay:
            result = receipt.response
            await db.commit()
            return result

        if stopped:
            root.cooperation_stopped = True
            signals = await _stop_members(db, uid, members)
        else:
            await _resume_tree(db, root, members)
            # 单独恢复过部分会话后也可以继续其余队列，不解除失败或单轮取消导致的普通暂停。
            for member in members:
                if not member.queue_paused:
                    continue
                member.queue_paused = False
                run, _ = await dispatch_head_in_transaction(db=db, agent_session=member, allow_paused=True)
                if run is not None:
                    ready.append(run)
        result = {"stopped": stopped, "root_thread_id": root.thread_id}
        receipt.response = result
        db.add(receipt)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise

    await _notify(signals)
    for run in ready:
        await enqueue_committed_run(db, run)
    return result
