"""校验 Run 租约并管理一次沙箱命令的执行。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from backend.configs import config
from backend.database import get_session_maker
from backend.database.repositories import AgentRunRepository
from backend.sandbox.providers.base import SandboxProvider
from backend.sandbox.transport import MAX_OUTPUT_BYTES, SETUP_SECONDS, ExecutionRequest
from backend.workspace.paths import workspace_paths

if TYPE_CHECKING:
    from backend.sandbox.providers.docker.provider import DockerProvider

logger = logging.getLogger(__name__)


async def _authorized(request: ExecutionRequest) -> bool:
    # 只在检查时占用数据库连接，准备环境和执行命令时都已结束事务。
    async with get_session_maker()() as db:
        repo = AgentRunRepository(db)
        run = await repo.get_run(request.run_id)
        if not run or run.agent_status != "running" or str(run.uid) != request.uid or str(run.thread_id) != request.thread_id:
            return False
        state = await repo.check_run_stopped(request.run_id, worker_id=request.owner)
        return not state.stopped


async def execute(request: ExecutionRequest, *, provider: SandboxProvider, locks, claim: Callable[[], Awaitable[None]]) -> dict:
    root = Path(config.save_dir).resolve() / "skills"
    _, skills = workspace_paths(request.uid, request.thread_id, root / request.skill_dir)
    timeout = min(request.timeout, config.sandbox_execute_timeout_seconds)
    # 同一用户共享工作区。串行化后再验租约，避免排队期间已取消的调用启动。
    lock = locks.setdefault(request.uid, asyncio.Lock())
    async with asyncio.timeout(SETUP_SECONDS) as setup, lock:
        if not await _authorized(request):
            raise PermissionError("Inactive Run")
        async with provider.prepare(
            request.uid, request.thread_id, run_id=request.run_id, skill_root=skills, command=request.command, timeout=timeout
        ) as start:
            if not await _authorized(request):
                raise PermissionError("Run expired during sandbox preparation")
            # 两种后端都必须等到原子领取成功才可以启动命令。
            await claim()
            setup.reschedule(None)
            result = await start()
    data = result.output.encode("utf-8")
    return {
        "command_id": request.command_id,
        "output": data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore"),
        "exit_code": result.exit_code,
        "truncated": result.truncated or len(data) > MAX_OUTPUT_BYTES,
    }


async def release_finished_sandboxes(provider: "DockerProvider", run_id: str | None = None) -> None:
    containers = await provider.run_containers(run_id)
    if not containers:
        return
    async with get_session_maker()() as db:
        finished = await AgentRunRepository(db).terminal_run_ids(list(containers))
    for rid in finished:
        cid = containers[rid]
        try:
            await provider.client.remove(cid)
        except Exception:
            logger.exception("Failed to remove Docker sandbox for Run %s (container %s)", rid, cid)
