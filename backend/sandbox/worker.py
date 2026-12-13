"""独立 ARQ 消费者。仅加载执行资源，无 Agent 启动、迁移或 Run 清理逻辑。"""

import asyncio
import logging
from weakref import WeakValueDictionary

from arq.connections import RedisSettings
from arq.worker import Worker

from backend.configs import config
from backend.database import postgres_manager
from backend.sandbox import service
from backend.sandbox.providers.factory import create_provider
from backend.sandbox.transport import (
    QUEUE_SECONDS,
    RESULT_SECONDS,
    SETUP_SECONDS,
    ExecutionRequest,
    codec,
    deserialize,
    discard_request,
    request_key,
    serialize,
)
from backend.storage.redis import AGENT_RUN_CANCEL_CHANNEL

logger = logging.getLogger(__name__)
REAP_INTERVAL_SECONDS = 30
CANCEL_POLL_SECONDS = 1.0


async def _listen_for_cancel(redis, wake: asyncio.Event) -> None:
    # 只唤醒 SQL 查询，不信任 Pub/Sub 消息携带的 ID。
    while True:
        try:
            async with redis.pubsub() as pubsub:
                await pubsub.subscribe(AGENT_RUN_CANCEL_CHANNEL)
                async for message in pubsub.listen():
                    if message["type"] == "message":
                        wake.set()
        except Exception:
            logger.warning("Sandbox notification unavailable, continuing SQL polling", exc_info=True)
        await asyncio.sleep(5)


async def _reap_sandboxes(provider, wake: asyncio.Event | None = None) -> None:
    wake = wake or asyncio.Event()

    async def inventory() -> None:
        # 背景巡检可能在等待远端响应，不能延迟新的 SQL 取消检查。
        while True:
            try:
                await service.release_finished_sandboxes(provider)
            except Exception:
                logger.exception("Sandbox inventory failed")
            await asyncio.sleep(REAP_INTERVAL_SECONDS)

    async with asyncio.TaskGroup() as group:
        group.create_task(inventory())
        while True:
            wake.clear()
            try:
                await service.release_finished_sandboxes(provider, inventory=False)
            except Exception:
                logger.exception("Sandbox SQL sweep failed")
            try:
                await asyncio.wait_for(wake.wait(), timeout=CANCEL_POLL_SECONDS)
            except TimeoutError:
                pass


async def startup(ctx: dict) -> None:
    codec()
    if not config.database_url:
        raise RuntimeError("Sandbox Service requires DATABASE_URL")
    ctx["provider"] = create_provider()
    ctx["locks"] = WeakValueDictionary()
    wake = asyncio.Event()
    ctx["reaper"] = asyncio.create_task(_reap_sandboxes(ctx["provider"], wake))
    if "redis" in ctx:
        ctx["cancel_listener"] = asyncio.create_task(_listen_for_cancel(ctx["redis"], wake))


async def shutdown(ctx: dict) -> None:
    try:
        tasks = [ctx.pop(key) for key in ("cancel_listener", "reaper") if key in ctx]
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
        request = ExecutionRequest.model_validate_json(codec().decrypt(payload, ttl=QUEUE_SECONDS))
        if request.command_id != command_id:
            raise ValueError("Invalid request identity")

        async def claim() -> None:
            nonlocal pending
            async with asyncio.timeout(5):
                current = await ctx["redis"].getdel(key)
            pending = False
            if current != payload:
                raise PermissionError("Request cancelled, expired or replaced")

        return await service.execute(request, provider=ctx["provider"], locks=ctx["locks"], claim=claim)
    except Exception as exc:
        logger.warning("Sandbox command failed: id=%s error=%s", command_id, type(exc).__name__)
        return {"command_id": command_id, "output": f"Sandbox command failed ({type(exc).__name__})", "exit_code": 1, "truncated": False}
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
