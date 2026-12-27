import asyncio
from dataclasses import dataclass, field
from typing import cast
from uuid import uuid4

from backend.infrastructure.database import postgres_manager
from backend.infrastructure.database.models import AgentRun
from backend.infrastructure.observability import logger
from backend.infrastructure.queue.agent_runs import enqueue_agent_run
from backend.sandbox.client import enqueue_sandbox_release
from backend.services.agent_service.collaboration.recovery import recover_wait
from backend.services.agent_service.repositories import AgentRunRepository, AgentTurnRepository
from backend.services.agent_service.repositories.agent_run_repository import AGENT_RUN_TERMINAL_STATUSES
from backend.services.agent_service.repositories.agent_turn_repository import get_turn_wait
from backend.services.agent_service.repositories.cooperation_runtime import deferred_member
from backend.worker.cancellation import wait_agent_run_cancel_signal

WORKER_ID = f"worker-{uuid4().hex}"

# Run lease：认领时写入 120 秒租约，每 30 秒续期；失去租约的 Worker 必须停止
# 执行，过期 Run 由扫描任务收敛为终态。
RUN_LEASE_SECONDS = 120.0
RUN_HEARTBEAT_SECONDS = 30.0
WORKER_MAX_TRIES = 3  # 最大执行尝试次数，包括首次执行和重试。


def init_worker_id(ctx) -> str:
    """初始化id"""
    if isinstance(ctx, dict):
        worker_id = ctx.get("worker_id")
        if isinstance(worker_id, str) and worker_id:
            return worker_id
    return WORKER_ID


def create_run_owner(ctx) -> str:
    """为当前的run创建worker归属"""
    return f"{init_worker_id(ctx)}:{uuid4().hex}"


@dataclass
class AgentRunController:
    """持有单个 Agent Run 的进程内取消状态与租约续期任务。"""

    run_id: str
    worker_id: str = ""
    lease_lost: bool = field(default=False, init=False)
    _cancel_event: asyncio.Event = field(
        default_factory=asyncio.Event,
        init=False,
    )
    _cancel_listener_task: asyncio.Task[None] | None = field(
        default=None,
        init=False,
    )
    _heartbeat_task: asyncio.Task[None] | None = field(
        default=None,
        init=False,
    )

    def start(self) -> None:
        """启动取消监听与租约续期，二者都只允许一个实例。"""

        if self._cancel_listener_task is None:
            self._cancel_listener_task = asyncio.create_task(self._watch_cancel_signal())
        if self._heartbeat_task is None:
            self._heartbeat_task = asyncio.create_task(self._heartbeat_lease())

    async def wait_cancel_signal(self) -> None:
        """等待当前 Run 的取消信号。"""
        await self._cancel_event.wait()

    async def has_cancel_signal(self) -> bool:
        """查询当前是否已有取消信号。"""
        return self._cancel_event.is_set()

    async def is_cancelled(self) -> bool:
        if self.lease_lost or self._cancel_event.is_set():
            return True

        stop = await _check_run_stopped(self.run_id, self.worker_id)
        if stop.stopped:
            # 用户取消和终态不是 lease 丢失；其余原因（owner/租约/execution
            # 不一致）都意味着当前 worker 已无权继续执行。
            if stop.reason not in {"cancel_requested", "terminal"}:
                self.lease_lost = True
            return True
        return False

    async def close(self) -> None:
        """取消并等待当前 Run 的取消监听与租约续期任务。"""

        tasks = [
            task
            for task in (self._cancel_listener_task, self._heartbeat_task)
            if task is not None
        ]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _heartbeat_lease(self) -> None:
        """周期性续租；续租失败说明 Run 已被其他 Worker 收敛，必须停止执行。"""

        while not self._cancel_event.is_set():
            await asyncio.sleep(RUN_HEARTBEAT_SECONDS)
            if self._cancel_event.is_set():
                return
            try:
                renewed = await _renew_run_lease(self.run_id, self.worker_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Agent Run 租约续期失败：run_id=%s", self.run_id
                )
                renewed = False
            if not renewed:
                # cancel_requested 不再续租，但它不是 lease 丢失；保留最后
                # 一次租约让当前 owner 完成取消收尾，超时由 reaper 收敛。
                stop = None
                try:
                    stop = await _check_run_stopped(self.run_id, self.worker_id)
                except Exception:
                    logger.exception(
                        "Agent Run 停止状态检查失败：run_id=%s", self.run_id
                    )
                if stop is not None and stop.reason == "cancel_requested":
                    self._cancel_event.set()
                    return
                logger.warning(
                    "Agent Run 租约丢失，停止执行：run_id=%s worker_id=%s",
                    self.run_id,
                    self.worker_id,
                )
                self.lease_lost = True
                self._cancel_event.set()
                return

    async def _watch_cancel_signal(self) -> None:
        while not self._cancel_event.is_set():
            try:
                if await wait_agent_run_cancel_signal(self.run_id):
                    self._cancel_event.set()
                    return
            except Exception:
                logger.exception("取消监听失败，将重新注册 run_id=%s", self.run_id)
            await asyncio.sleep(1)


async def set_run_running(run_id: str, *, worker_id: str) -> AgentRun | None:
    """认领 Run 并写入租约；后续由 heartbeat 任务续期。"""

    async with postgres_manager.get_async_session_context() as db:
        agent_run_repo = AgentRunRepository(db)
        return await agent_run_repo.set_running(
            run_id,
            worker_id=worker_id,
            lease_seconds=RUN_LEASE_SECONDS,
        )


async def _renew_run_lease(run_id: str, worker_id: str) -> bool:
    """续期当前 Run 的租约；owner 或租约失效时返回 False。"""

    async with postgres_manager.get_async_session_context() as db:
        agent_run_repo = AgentRunRepository(db)
        return await agent_run_repo.renew_lease(
            run_id,
            worker_id=worker_id,
            lease_seconds=RUN_LEASE_SECONDS,
        )


async def reconcile_expired_run_leases() -> int:
    """逐个事务复核失联候选，某个 Run 结算失败不影响后续任务。"""
    async with postgres_manager.get_async_session_context() as db:
        candidates = await AgentRunRepository(db).expired_lease_candidates()
    failures = 0
    settled = 0
    for run_id in candidates:
        try:
            async with postgres_manager.get_async_session_context() as db:
                run = await AgentRunRepository(db).reconcile_expired_lease(run_id)
                if run is None:
                    continue
                status = str(run.agent_status)
                turn_id = str(run.turn_id) if run.turn_id is not None else None
        except Exception:
            failures += 1
            logger.exception("失联执行收尾失败：run_id=%s", run_id)
            continue

        settled += 1
        logger.warning("Agent Run 租约过期或未认领取消，已收敛：run_id=%s status=%s", run_id, status)
        try:
            await notify_run_terminal(run_id, status, turn_id)
        except Exception:
            failures += 1
            logger.exception("失联执行已结算，后续通知失败：run_id=%s", run_id)
    if failures:
        raise RuntimeError(f"失联执行收尾或通知失败 {failures} 条")
    return settled


async def _enqueue_pending(run: AgentRun) -> None:
    wait = get_turn_wait(run)
    deferred = (getattr(run, "run_metadata", None) or {}).get("cooperation_deferred_at")
    if deferred:
        await enqueue_agent_run(str(run.id), wake_token=f"slot:{deferred}")
    elif wait:
        # 原始 ARQ Job 可能还在结束或留有结果，每次挂起使用自己的去重键。
        await enqueue_agent_run(str(run.id), wake_token=wait["token"])
    else:
        await enqueue_agent_run(str(run.id))


async def suspend_for_turns(run_id: str, worker_id: str, groups: list[dict]) -> None:
    async with postgres_manager.get_async_session_context() as db:
        run = await AgentRunRepository(db).suspend_for_turns(run_id, worker_id, groups)
        turn_id = str(run.turn_id) if run.turn_id is not None else None
    await notify_run_terminal(run_id, "interrupted", turn_id)
    await recover_cooperation_waits(waiting_turn_id=turn_id)


async def recover_cooperation_waits(*, waiting_turn_id: str | None = None, completed_turn_id: str | None = None) -> None:
    """就绪通知与定期巡检共用行锁裁决。提交后才投递，失败保留 pending。"""
    if waiting_turn_id:
        candidates = [waiting_turn_id]
    else:
        async with postgres_manager.get_async_session_context() as db:
            candidates = await AgentTurnRepository(db).cooperation_waiters(completed_turn_id)
    failures = 0
    for turn_id in candidates:
        try:
            async with postgres_manager.get_async_session_context() as db:
                successor = await recover_wait(db, turn_id)
                run_id = str(successor.id) if successor else None
            if run_id:
                await enqueue_agent_run(run_id)
        except Exception:
            failures += 1
            logger.exception("协作等待恢复失败，交给巡检 turn_id=%s", turn_id)
    if failures and waiting_turn_id is None and completed_turn_id is None:
        raise RuntimeError(f"协作等待恢复失败 {failures} 条")


async def wake_turn_waiters(turn_id: str) -> None:
    # 新等待点创建同轮恢复段，升级前挂起的 pending 记录保留旧唤醒协议。
    try:
        await recover_cooperation_waits(completed_turn_id=turn_id)
    except Exception:
        logger.exception("协作等待扫描失败，交给巡检 turn_id=%s", turn_id)
    try:
        async with postgres_manager.get_async_session_context() as db:
            turns = AgentTurnRepository(db)
            ready = []
            for run in await turns.parent_waiters(turn_id):
                wait = get_turn_wait(run)
                if wait is not None and await turns.wait_ready(wait):
                    ready.append(run)
        for run in ready:
            await _enqueue_pending(run)
    except Exception:
        logger.exception("唤醒等待者失败，交给定期补投 turn_id=%s", turn_id)


async def recover_unclaimed_pending_runs() -> int:
    """补投仍未认领的 Run。一个队列故障不能阻止本批其他 Run。"""
    async with postgres_manager.get_async_session_context() as db:
        runs = await AgentRunRepository(db).recover_unclaimed_pending_runs()
    failures = 0
    for run in runs:
        try:
            await _enqueue_pending(run)
        except Exception:
            failures += 1
            logger.exception("未认领的 pending Agent Run 重新入队失败：run_id=%s", run.id)
    if failures:
        raise RuntimeError(f"未认领 Run 补投失败 {failures} 条")
    return len(runs)


async def _request_cleanup(run_id: str) -> None:
    try:
        await enqueue_sandbox_release(run_id)
    except Exception:
        logger.exception("沙箱释放通知失败，交给巡检 run_id=%s", run_id)


async def release_run_for_retry(run_id: str, *, worker_id: str) -> bool:
    """数据库中的执行次数跨 Redis 重投保留。只有当前有效执行者可让出任务。"""
    async with postgres_manager.get_async_session_context() as db:
        runs = AgentRunRepository(db)
        execution = await runs.agent_run_execution_repo.get_active_execution(run_id, worker_id=worker_id)
        if execution is None or cast(int, execution.execution_no) >= WORKER_MAX_TRIES:
            return False
        if not await runs.release_for_retry(run_id, worker_id=worker_id):
            return False
    await _request_cleanup(run_id)
    return True


async def set_run_terminal(
    run_id: str,
    *,
    status: str,
    worker_id: str,
    error: str | None = None,
    error_type: str | None = None,
) -> tuple[str | None, bool]:
    """用于agent的run事件的结束(无论何种状态), 当状态确实改变后,改变agent的状态,"""
    async with postgres_manager.get_async_session_context() as db:
        agent_run_repo = AgentRunRepository(db)
        terminal = await agent_run_repo.set_agent_terminal(
            run_id,
            status=status,
            worker_id=worker_id,
            error=error,
            error_type=error_type,
        )

        current_agent_status = str(terminal.run.agent_status) if terminal.run else None
        turn_id = getattr(terminal.run, "turn_id", None)
    if terminal.changed:
        await notify_run_terminal(run_id, current_agent_status, turn_id)
    return current_agent_status, terminal.changed


async def notify_run_terminal(
    run_id: str, status: str | None, turn_id: str | None,
    *, next_run_id: str | None = None,
) -> None:
    """只执行提交后的副作用。转向的后继已持久化，投递失败时由 pending 扫描补投。"""
    if status in {"completed", "failed", "cancelled"} and turn_id:
        await wake_turn_waiters(str(turn_id))
    if status in AGENT_RUN_TERMINAL_STATUSES:
        await _request_cleanup(run_id)
        try:
            async with postgres_manager.get_async_session_context() as db:
                deferred = await deferred_member(db, run_id)
            if deferred:
                await _enqueue_pending(deferred)
        except Exception:
            logger.exception("名额释放后补投失败，留待巡检：run_id=%s", run_id)
    if next_run_id:
        try:
            await enqueue_agent_run(next_run_id)
        except Exception:
            logger.exception("转向后继投递失败，保留 pending run_id=%s", next_run_id)


async def _check_run_stopped(run_id: str, worker_id: str):
    """用 repository 的 execution/lease 判定当前 worker 是否仍可执行。"""

    async with postgres_manager.get_async_session_context() as db:
        return await AgentRunRepository(db).check_run_stopped(
            run_id,
            worker_id=worker_id,
        )
