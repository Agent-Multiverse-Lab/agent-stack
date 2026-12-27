"""独立 ARQ 消费者。仅加载执行资源，无 Agent 启动、迁移或 Run 清理逻辑。"""

import asyncio
import logging
from typing import TYPE_CHECKING, cast
from weakref import WeakValueDictionary

from arq.connections import RedisSettings
from arq.worker import Worker

from backend.configs import config
from backend.infrastructure.database import postgres_manager
from backend.sandbox import docker_runtime, operations, service
from backend.sandbox.probe import probe_environment
from backend.sandbox.providers.factory import create_provider
from backend.sandbox.transport import (
    QUEUE_SECONDS,
    RESULT_SECONDS,
    SETUP_SECONDS,
    EnvironmentProbe,
    codec,
    deserialize,
    discard_request,
    request_key,
    sandbox_request,
    serialize,
)

if TYPE_CHECKING:
    from backend.sandbox.providers.cube.provider_service import SandboxProviderService

logger = logging.getLogger(__name__)
REAP_INTERVAL_SECONDS = 30
COMMAND_CHECK_SECONDS = 2


async def _reap_sandboxes(provider) -> None:
    while True:
        try:
            await service.release_finished_sandboxes(provider)
        except Exception:
            logger.exception("Docker sandbox sweep failed")
        await asyncio.sleep(REAP_INTERVAL_SECONDS)


async def _reconcile_commands(provider) -> None:
    """独立于 ARQ 并发名额。即使所有执行槽都在等 Docker 输出也能响应取消。"""
    while True:
        try:
            await service.release_candidates(provider, await docker_runtime.due_ids())
        except Exception:
            logger.exception("Docker command recovery failed")
        await asyncio.sleep(COMMAND_CHECK_SECONDS)


async def _cancel_commands(provider) -> None:
    while True:
        try:
            await service.cancel_pending_commands(provider)
        except Exception:
            logger.exception("Docker command cancellation sweep failed")
        await asyncio.sleep(COMMAND_CHECK_SECONDS)


async def startup(ctx: dict) -> None:
    codec()
    if not config.database_url:
        raise RuntimeError("Sandbox Service requires DATABASE_URL")
    ctx["provider"] = create_provider()
    ctx["locks"] = WeakValueDictionary()
    if config.sandbox_provider == "docker":
        ctx["reaper"] = asyncio.create_task(_reap_sandboxes(ctx["provider"]))
        ctx["canceller"] = asyncio.create_task(_cancel_commands(ctx["provider"]))
        ctx["command_reaper"] = asyncio.create_task(_reconcile_commands(ctx["provider"]))
    else:
        cube = cast("SandboxProviderService", ctx["provider"])
        ctx["operations"] = asyncio.create_task(operations.serve_operations(cube, ctx["locks"]))


async def shutdown(ctx: dict) -> None:
    try:
        tasks = [ctx.pop(key) for key in ("reaper", "command_reaper", "canceller", "operations") if key in ctx]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ctx["provider"].shutdown_async()
    finally:
        await postgres_manager.dispose()


async def execute_command(ctx: dict, command_id: str) -> dict:
    """准备期间允许调用方撤销请求，启动命令前才原子领取。"""
    key = request_key(command_id)
    pending = False
    try:
        if ctx["job_id"] != f"sandbox:{command_id}":
            raise ValueError("Invalid job identity")
        pending = True
        async with asyncio.timeout(5):
            payload = await ctx["redis"].getex(key, ex=SETUP_SECONDS)
        if not payload:
            raise ValueError("Missing or expired request")
        request = sandbox_request.validate_json(codec().decrypt(payload, ttl=QUEUE_SECONDS))
        if request.command_id != command_id:
            raise ValueError("Invalid request identity")

        async def claim() -> None:
            nonlocal pending
            async with asyncio.timeout(5):
                current = await ctx["redis"].getdel(key)
            pending = False
            if current != payload:
                raise PermissionError("Request cancelled, expired or replaced")

        if isinstance(request, EnvironmentProbe):
            await claim()
            return await probe_environment(request, ctx["provider"], ctx["locks"])
        return await service.execute(request, provider=ctx["provider"], locks=ctx["locks"], claim=claim)
    except Exception as exc:
        logger.warning("Sandbox command failed: id=%s error=%s", command_id, type(exc).__name__)
        output = f"Sandbox command failed ({type(exc).__name__})"
        if config.sandbox_provider == "docker":
            from backend.sandbox.providers.docker.provider import DockerCapacityError

            if isinstance(exc, DockerCapacityError):
                output = str(exc)
        return {"command_id": command_id, "output": output, "exit_code": 1, "truncated": False}
    finally:
        if pending:
            await discard_request(ctx["redis"], key)


async def release_sandbox(ctx: dict, run_id: str) -> None:
    if ctx["job_id"] != f"sandbox-release:{run_id}":
        raise ValueError("Invalid release job identity")
    await service.release_finished_sandboxes(ctx["provider"], run_id)


def build_worker() -> Worker:
    codec()
    return Worker(
        functions=[execute_command, release_sandbox] if config.sandbox_provider == "docker" else [execute_command],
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
