import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import uuid4

from backend.agents.repositories import AgentRunRepository, AgentTurnRepository
from backend.agents.repositories.agent_run_repository import AGENT_RUN_TERMINAL_STATUSES
from backend.agents.repositories.agent_turn_repository import get_turn_wait
from backend.agents.services.cooperation_recovery import recover_wait
from backend.database import postgres_manager
from backend.database.models import AgentRun
from backend.sandbox.client import enqueue_sandbox_release
from backend.service.arq_queue_servcie import (
    enqueue_agent_run,
    publish_agent_run_cancel_signal,
)
from backend.utils import logger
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


async def _publish_cascaded_cancel_signals(signal_run_ids: Sequence[str]) -> None:
    """去重并依次发布级联取消信号，单条失败不影响其余信号与后续收尾。"""

    for signal_run_id in sorted(set(signal_run_ids)):
        try:
            await publish_agent_run_cancel_signal(signal_run_id)
        except Exception:
            logger.exception(
                "级联取消子 Agent Run 信号发布失败：run_id=%s", signal_run_id
            )


async def reconcile_expired_run_leases() -> int:
    """把租约过期或未认领取消的 Run 收敛为失败/取消终态，并级联取消子 Run。"""

    async with postgres_manager.get_async_session_context() as db:
        agent_run_repo = AgentRunRepository(db)
        runs, signal_run_ids = await agent_run_repo.reconcile_expired_leases()
    for run in runs:
        logger.warning(
            "Agent Run 租约过期或未认领取消，已收敛：run_id=%s status=%s",
            run.id,
            run.agent_status,
        )
    await _publish_cascaded_cancel_signals(signal_run_ids)
    return len(runs)


async def _enqueue_pending(run: AgentRun) -> None:
    wait = get_turn_wait(run)
    if wait:
        # 原始 ARQ Job 可能还在结束或留有结果，每次挂起使用自己的去重键。
        await enqueue_agent_run(str(run.id), wake_token=wait["token"])
    else:
        await enqueue_agent_run(str(run.id))


async def suspend_for_turns(run_id: str, worker_id: str, groups: list[dict]) -> None:
    async with postgres_manager.get_async_session_context() as db:
        run = await AgentRunRepository(db).suspend_for_turns(run_id, worker_id, groups)
    await recover_cooperation_waits(waiting_turn_id=run.turn_id)


async def recover_cooperation_waits(*, waiting_turn_id: str | None = None, child_turn_id: str | None = None) -> None:
    """就绪通知与定期巡检共用行锁裁决。提交后才投递，失败保留 pending。"""
    if waiting_turn_id:
        candidates = [waiting_turn_id]
    else:
        async with postgres_manager.get_async_session_context() as db:
            candidates = await AgentTurnRepository(db).cooperation_waiters(child_turn_id)
    for turn_id in candidates:
        try:
            async with postgres_manager.get_async_session_context() as db:
                successor = await recover_wait(db, turn_id)
                run_id = successor.id if successor else None
            if run_id:
                await enqueue_agent_run(run_id)
        except Exception:
            logger.exception("协作等待恢复失败，交给巡检 turn_id=%s", turn_id)


async def wake_turn_waiters(turn_id: str) -> None:
    # 新等待点创建同轮恢复段，升级前挂起的 pending 记录保留旧唤醒协议。
    try:
        await recover_cooperation_waits(child_turn_id=turn_id)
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
    """补投未认领的 pending Run，并将派发超时的 Run 收敛为 failed。"""

    async with postgres_manager.get_async_session_context() as db:
        agent_run_repo = AgentRunRepository(db)
        requeue_runs, timed_out_runs = await agent_run_repo.recover_unclaimed_pending_runs()
    for run in timed_out_runs:
        logger.warning(
            "Agent Run 派发超时，已收敛为失败：run_id=%s",
            run.id,
        )
    for run in requeue_runs:
        try:
            await _enqueue_pending(run)
        except Exception:
            logger.exception("未认领的 pending Agent Run 重新入队失败：run_id=%s", run.id)
    await recover_cooperation_waits()
    return len(timed_out_runs)


async def release_run_for_retry(run_id: str, *, worker_id: str) -> bool:
    async with postgres_manager.get_async_session_context() as db:
        return await AgentRunRepository(db).release_for_retry(
            run_id, worker_id=worker_id
        )


async def set_run_terminal(
    run_id: str,
    *,
    status: str,
    worker_id: str,
    error: str | None = None,
    error_type: str | None = None,
) -> tuple[str | None, bool]:
    """用于agent的run事件的结束(无论何种状态), 当状态确实改变后,改变agent的状态,"""
    signal_run_ids: list[str] = []
    async with postgres_manager.get_async_session_context() as db:
        agent_run_repo = AgentRunRepository(db)
        terminal = await agent_run_repo.set_agent_terminal(
            run_id,
            status=status,
            worker_id=worker_id,
            error=error,
            error_type=error_type,
        )
        signal_run_ids = list(terminal.cascaded_signal_run_ids)

        current_agent_status = str(terminal.run.agent_status) if terminal.run else None
        turn_id = getattr(terminal.run, "turn_id", None)
    await notify_run_terminal(run_id, current_agent_status, turn_id, signal_run_ids)
    return current_agent_status, terminal.changed


async def notify_run_terminal(
    run_id: str, status: str | None, turn_id: str | None, signal_run_ids: Sequence[str],
    *, next_run_id: str | None = None,
) -> None:
    """只执行提交后的副作用。转向的后继已持久化，投递失败时由 pending 扫描补投。"""
    if status in {"completed", "failed", "cancelled"} and turn_id:
        await wake_turn_waiters(str(turn_id))
    if status in AGENT_RUN_TERMINAL_STATUSES:
        try:
            await enqueue_sandbox_release(run_id)
        except Exception:
            logger.exception("沙箱释放通知失败，交给巡检 run_id=%s", run_id)
    await _publish_cascaded_cancel_signals(signal_run_ids)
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
