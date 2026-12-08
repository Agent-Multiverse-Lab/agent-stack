"""独立 ARQ 消费者。仅加载执行资源，无 Agent 启动、迁移或 Run 清理逻辑。"""

import asyncio
import logging
from pathlib import Path
from weakref import WeakValueDictionary

from arq.connections import RedisSettings
from arq.logs import default_log_config
from arq.worker import Worker

from server.sandbox_runner.providers.cube.provider_service import SandboxProviderService
from src.configs import config
from src.database import get_session_maker, postgres_manager
from src.database.repositories import AgentRunRepository
from src.sandbox.transport import (
    MAX_OUTPUT_BYTES,
    QUEUE_SECONDS,
    RESULT_SECONDS,
    SETUP_SECONDS,
    ExecutionRequest,
    codec,
    deserialize,
    request_key,
    serialize,
)
from src.workspace.paths import workspace_paths

logger = logging.getLogger(__name__)


async def startup(ctx: dict) -> None:
    codec()
    if not config.cube_template_id or not config.database_url:
        raise RuntimeError("Sandbox Runner requires CUBE_TEMPLATE_ID and DATABASE_URL")
    ctx["provider"] = SandboxProviderService()
    ctx["locks"] = WeakValueDictionary()


async def shutdown(ctx: dict) -> None:
    try:
        await ctx["provider"].shutdown_async()
    finally:
        await postgres_manager.dispose()


async def _authorized(request: ExecutionRequest) -> bool:
    # 只在检查时占用数据库连接，不把事务带入 VM 创建或命令执行。
    async with get_session_maker()() as db:
        repo = AgentRunRepository(db)
        run = await repo.get_run(request.run_id)
        if not run or run.agent_status != "running" or str(run.uid) != request.uid or str(run.thread_id) != request.thread_id:
            return False
        state = await repo.check_run_stopped(request.run_id, worker_id=request.owner)
        return not state.stopped


async def _execute(ctx: dict, request: ExecutionRequest) -> dict:
    provider = ctx["provider"]
    root = Path(config.save_dir).resolve() / "skills"
    _, skills = workspace_paths(request.uid, request.thread_id, root / request.skill_dir)
    timeout = min(request.timeout, config.sandbox_execute_timeout_seconds)
    # 同一用户共享 Cube VM。串行化后再验租约，避免排队期间已取消的调用启动。
    lock = ctx["locks"].setdefault(request.uid, asyncio.Lock())
    async with asyncio.timeout(SETUP_SECONDS) as setup, lock:
        if not await _authorized(request):
            raise PermissionError("Inactive Run")
        sid = await provider.acquire_async(request.uid, request.thread_id, skill_root=skills)
        try:
            if not await _authorized(request):
                raise PermissionError("Run expired while acquiring the VM")
            # 准备期限包含同用户排队和 VM 唤醒。进程启动后由 VM 内的 timeout 管理。
            setup.reschedule(None)
            backend = provider.get(sid)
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


async def execute_command(ctx: dict, command_id: str) -> dict:
    """一次性取走短期请求。领取后失败只报告错误，禁止重新启动原命令。"""
    try:
        if ctx["job_id"] != f"sandbox:{command_id}":
            raise ValueError("Invalid job identity")
        payload = await ctx["redis"].getdel(request_key(command_id))
        if not payload:
            raise ValueError("Missing or expired request")
        request = ExecutionRequest.model_validate_json(codec().decrypt(payload, ttl=QUEUE_SECONDS))
        if request.command_id != command_id:
            raise ValueError("Invalid request identity")
        return await _execute(ctx, request)
    except Exception as exc:
        logger.warning("Sandbox command failed: id=%s error=%s", command_id, type(exc).__name__)
        return {"command_id": command_id, "output": f"Sandbox command failed ({type(exc).__name__})", "exit_code": 1, "truncated": False}


def build_worker() -> Worker:
    codec()
    return Worker(
        functions=[execute_command],
        queue_name=config.sandbox_queue_name,
        redis_settings=RedisSettings.from_dsn(config.redis_url),
        on_startup=startup,
        on_shutdown=shutdown,
        job_serializer=serialize,
        job_deserializer=deserialize,
        max_jobs=config.sandbox_max_jobs,
        max_tries=1,
        retry_jobs=False,
        keep_result=RESULT_SECONDS,
        job_timeout=SETUP_SECONDS + config.sandbox_execute_timeout_seconds + 15,
        health_check_interval=5,
        log_results=False,
    )


if __name__ == "__main__":
    from logging.config import dictConfig

    dictConfig(default_log_config())
    build_worker().run()
