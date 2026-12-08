"""仅在 execute 时连接 Runner 队列，等待一次有界回执。"""

import asyncio
from pathlib import Path
from uuid import uuid4

from arq.connections import RedisSettings, create_pool
from arq.constants import health_check_key_suffix

from src.configs import config
from src.sandbox.transport import (
    QUEUE_SECONDS,
    SETUP_SECONDS,
    ExecutionRequest,
    codec,
    deserialize,
    request_key,
    run_owner,
    serialize,
)
from src.workspace.paths import workspace_paths


async def execute(context, command: str, timeout: int | None) -> dict:
    if not command.strip() or (timeout is not None and timeout <= 0):
        raise ValueError("Invalid command or timeout")
    _, skills = workspace_paths(context.uid, context.thread_id, context.skill_root)
    command_id = uuid4().hex
    request = ExecutionRequest(
        command_id=command_id,
        run_id=context.run_id,
        owner=run_owner.get(),
        uid=context.uid,
        thread_id=context.thread_id,
        command=command,
        timeout=min(timeout or config.sandbox_execute_timeout_seconds, config.sandbox_execute_timeout_seconds),
        skill_dir=skills.relative_to(Path(config.save_dir).resolve() / "skills").as_posix(),
    )
    payload = codec().encrypt(request.model_dump_json().encode())
    queue = config.sandbox_queue_name
    key = request_key(command_id)
    async with asyncio.timeout(5):
        redis = await create_pool(RedisSettings.from_dsn(config.redis_url), job_serializer=serialize, job_deserializer=deserialize)
    async with redis:
        try:
            async with asyncio.timeout(5):
                if not await redis.exists(queue + health_check_key_suffix):
                    raise ConnectionError("Sandbox Runner unavailable")
                await redis.set(key, payload, ex=QUEUE_SECONDS)
                job = await redis.enqueue_job("execute_command", command_id, _job_id=f"sandbox:{command_id}", _queue_name=queue, _expires=QUEUE_SECONDS)
                if job is None:
                    raise RuntimeError("Duplicate sandbox job")
            async with asyncio.timeout(QUEUE_SECONDS + SETUP_SECONDS + request.timeout + 20):
                result = await job.result(poll_delay=0.2)
            if result.pop("command_id") != command_id:
                raise RuntimeError("Mismatched command result")
            return result
        finally:
            # 未领取的请求在调用方退出时撤销，Redis 不可用时由短 TTL 收口。
            try:
                async with asyncio.timeout(1):
                    await redis.delete(key)
            except Exception:
                pass
