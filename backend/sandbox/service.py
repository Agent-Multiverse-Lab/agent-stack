"""校验 Run 租约并管理一次沙箱命令的执行。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from weakref import WeakValueDictionary

from backend.configs import config
from backend.database import get_session_maker
from backend.database.repositories import AgentRunRepository
from backend.database.repositories.turn_repository import SandboxScope, TurnRepository
from backend.sandbox.providers.base import SandboxProvider
from backend.sandbox.transport import MAX_OUTPUT_BYTES, SETUP_SECONDS, ExecutionRequest
from backend.workspace.paths import workspace_paths

# 部署约束为每个队列一个进程。创建与回收互斥，执行输出等待不持此锁。
_lifecycle_locks: WeakValueDictionary[tuple[SandboxProvider, str], asyncio.Lock] = WeakValueDictionary()
logger = logging.getLogger(__name__)


async def _active(repo: AgentRunRepository, request: ExecutionRequest, *, lock: bool = False) -> SandboxScope | None:
    run = await repo.get_run(request.run_id, for_update=lock)
    if not run or run.agent_status != "running" or str(run.uid) != request.uid or str(run.thread_id) != request.thread_id:
        return None
    state = await repo.check_run_stopped(request.run_id, worker_id=request.owner)
    return None if state.stopped else SandboxScope.for_run(run)


async def _authorized(request: ExecutionRequest, *, reserve: str | None = None) -> SandboxScope | None:
    async with get_session_maker()() as db:
        scope = await _active(AgentRunRepository(db), request, lock=reserve is not None)
        if scope and reserve is not None:
            await TurnRepository(db).reserve(scope, reserve)
            await db.commit()
        return scope


@asynccontextmanager
async def _guard_start(request: ExecutionRequest):
    """与取消、终态写入按 Run 行锁排序。只覆盖启动握手，不等命令输出。"""
    async with get_session_maker()() as db:
        if not await _active(AgentRunRepository(db), request, lock=True):
            raise PermissionError("Run stopped before command start")
        yield


async def execute(request: ExecutionRequest, *, provider: SandboxProvider, locks, claim: Callable[[], Awaitable[None]]) -> dict:
    root = Path(config.save_dir).resolve() / "skills"
    _, skills = workspace_paths(request.uid, request.thread_id, root / request.skill_dir)
    timeout = min(request.timeout, config.sandbox_execute_timeout_seconds)
    # 同一用户共享工作区。串行化后再验租约，避免排队期间已取消的调用启动。
    lock = locks.setdefault(request.uid, asyncio.Lock())
    async with asyncio.timeout(SETUP_SECONDS) as setup, lock, AsyncExitStack() as stack:
        async with _lifecycle_locks.setdefault((provider, request.uid), asyncio.Lock()):
            scope = await _authorized(request, reserve=provider.backend)
            if not scope:
                raise PermissionError("Inactive Run")
            start = await stack.enter_async_context(provider.prepare(request.uid, request.thread_id, scope=scope, skill_root=skills, command=request.command, timeout=timeout))
        if await _authorized(request) != scope:
            raise PermissionError("Run expired during sandbox preparation")
        await claim()
        setup.reschedule(None)
        result = await start(_guard_start(request))
    data = result.output.encode("utf-8")
    return {
        "command_id": request.command_id,
        "output": data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore"),
        "exit_code": result.exit_code,
        "truncated": result.truncated or len(data) > MAX_OUTPUT_BYTES,
    }


async def release_finished_sandboxes(
    provider: SandboxProvider,
    owner_id: str | None = None,
    *,
    inventory: bool = True,
) -> None:
    """SQL 决定回收对象。快速检查只读登记行，完整巡检也发现迟到的实例。"""
    discovered = await provider.inventory() if inventory and owner_id is None else set()

    async def pending(target: str | None):
        async with get_session_maker()() as db:
            return await TurnRepository(db).releasable(
                provider.backend,
                config.sandbox_idle_timeout_seconds,
                owner_id=target,
                discovered=discovered,
            )

    async def release(scope: SandboxScope) -> None:
        try:
            async with _lifecycle_locks.setdefault((provider, scope.uid), asyncio.Lock()):
                # 等待创建期间可能已经 resume，必须重新核实归属和最新主 Run。
                if scope not in await pending(scope.owner_id):
                    return
                await provider.release_scope(scope)
                async with get_session_maker()() as db:
                    await TurnRepository(db).released(scope, provider.backend)
                    await db.commit()
        except Exception:
            logger.exception("Failed to release sandbox for Turn %s (owner %s)", scope.turn_id, scope.owner_id)

    await asyncio.gather(*(release(scope) for scope in await pending(owner_id)))
