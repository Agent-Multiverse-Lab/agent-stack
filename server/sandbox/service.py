"""校验 Run 租约并管理一次沙箱命令的执行。"""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from src.configs import config
from src.database import get_session_maker
from src.database.repositories import AgentRunRepository
from src.sandbox.transport import MAX_OUTPUT_BYTES, SETUP_SECONDS, ExecutionRequest
from src.workspace.paths import workspace_paths


async def _authorized(request: ExecutionRequest) -> bool:
    # 只在检查时占用数据库连接，不把事务带入 VM 创建或命令执行。
    async with get_session_maker()() as db:
        repo = AgentRunRepository(db)
        run = await repo.get_run(request.run_id)
        if not run or run.agent_status != "running" or str(run.uid) != request.uid or str(run.thread_id) != request.thread_id:
            return False
        state = await repo.check_run_stopped(request.run_id, worker_id=request.owner)
        return not state.stopped


async def execute(request: ExecutionRequest, *, provider, locks, claim: Callable[[], Awaitable[None]]) -> dict:
    root = Path(config.save_dir).resolve() / "skills"
    _, skills = workspace_paths(request.uid, request.thread_id, root / request.skill_dir)
    timeout = min(request.timeout, config.sandbox_execute_timeout_seconds)
    # 同一用户共享 Cube VM。串行化后再验租约，避免排队期间已取消的调用启动。
    lock = locks.setdefault(request.uid, asyncio.Lock())
    async with asyncio.timeout(SETUP_SECONDS) as setup, lock:
        if not await _authorized(request):
            raise PermissionError("Inactive Run")
        sid = await provider.acquire_async(request.uid, request.thread_id, skill_root=skills)
        try:
            if not await _authorized(request):
                raise PermissionError("Run expired while acquiring the VM")
            backend = provider.get(sid)
            # 取走请求后即提交执行。排队、VM 唤醒及领取都受准备期限限制。
            await claim()
            setup.reschedule(None)
            result = await asyncio.to_thread(backend.execute, request.command, timeout=timeout)
        finally:
            provider.release(sid)
    data = result.output.encode("utf-8")
    return {
        "command_id": request.command_id,
        "output": data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore"),
        "exit_code": result.exit_code,
        "truncated": result.truncated or len(data) > MAX_OUTPUT_BYTES,
    }
