"""用户显式停止整棵协作树，继续操作仅消费仍在排队的输入。"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentRunRepository
from backend.agents.repositories.cooperation_runtime import (
    active_run_ids,
    is_tree_stopped,
    lock_tree,
    require_tree_running,
    stopped_roots,
    tree_cleanup_pending,
)
from backend.agents.repositories.input_receipt import AgentInputReceiptRepository
from backend.agents.services.scheduler import dispatch_head_in_transaction, enqueue_committed_run
from backend.database.session import session_context
from backend.exception import AgentRunConflictError
from backend.service.arq_queue_servcie import publish_agent_run_cancel_signal
from backend.utils import logger

__all__ = ["control_tree", "is_tree_stopped", "require_tree_running"]


async def _stop_members(db, uid, members) -> list[str]:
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
        event_type = "agent.session.tree.stop" if stopped else "agent.session.tree.continue"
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
        elif root.cooperation_stopped:
            if await active_run_ids(db, uid, members) or await tree_cleanup_pending(db, members):
                raise AgentRunConflictError("仍在停止协作任务，清理完成后才能继续队列")
            root.cooperation_stopped = False
            await db.flush()
            for member in members:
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
