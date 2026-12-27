"""向沙箱队列提交命令及 Run 结束后的回收通知。"""

import asyncio
import logging
from pathlib import Path
from uuid import uuid4

from arq.connections import RedisSettings, create_pool
from arq.constants import health_check_key_suffix

from backend.configs import config
from backend.sandbox.transport import (
    QUEUE_SECONDS,
    SETUP_SECONDS,
    EnvironmentProbe,
    ExecutionRequest,
    codec,
    deserialize,
    discard_request,
    request_key,
    run_environment,
    run_owner,
    serialize,
)
from backend.services.workspace_service import is_skill_view, workspace_paths

logger = logging.getLogger(__name__)


async def enqueue_sandbox_release(run_id: str) -> bool:
    if config.sandbox_provider != "docker":
        return True
    try:
        async with asyncio.timeout(2):
            redis = await create_pool(RedisSettings.from_dsn(config.redis_url), job_serializer=serialize, job_deserializer=deserialize)
            async with redis:
                await redis.enqueue_job(
                    "release_sandbox",
                    run_id,
                    _queue_name=config.sandbox_queue_name,
                    _job_id=f"sandbox-release:{run_id}",
                    _expires=QUEUE_SECONDS,
                )
    except Exception:
        # 终态已提交，未投递的回收请求由沙箱服务巡检补偿。
        logger.warning("Could not enqueue sandbox release for Run %s", run_id, exc_info=True)
        return False
    return True


async def execute(context, command: str, timeout: int | None) -> dict:
    if not command.strip() or (timeout is not None and timeout <= 0):
        raise ValueError("Invalid command or timeout")
    _, skills = workspace_paths(context.uid, context.thread_id, context.skill_root)
    projected = is_skill_view(skills, context.uid)
    command_id = uuid4().hex
    snapshot = run_environment.get()
    if snapshot is not None and snapshot[0] != context.uid:
        raise PermissionError("Sandbox environment owner mismatch")
    request = ExecutionRequest(
        environment=snapshot[1] if snapshot else {},
        command_id=command_id,
        run_id=context.run_id,
        owner=run_owner.get(),
        uid=context.uid,
        thread_id=context.thread_id,
        command=command,
        timeout=min(timeout or config.sandbox_execute_timeout_seconds, config.sandbox_execute_timeout_seconds),
        skill_dir=skills.name if projected else skills.relative_to(Path(config.save_dir).resolve() / "skills").as_posix(),
        skill_view=projected,
    )
    return await submit(request)


async def submit(request: ExecutionRequest | EnvironmentProbe) -> dict:
    """命令和验证共用加密请求、一次性领取和过期规则。"""
    command_id = request.command_id
    payload = codec().encrypt(request.model_dump_json().encode())
    queue = config.sandbox_queue_name
    key = request_key(command_id)
    async with asyncio.timeout(5):
        redis = await create_pool(RedisSettings.from_dsn(config.redis_url), job_serializer=serialize, job_deserializer=deserialize)
    async with redis:
        submitted = False
        received = False
        try:
            async with asyncio.timeout(5):
                if not await redis.exists(queue + health_check_key_suffix):
                    raise ConnectionError("Sandbox Service unavailable")
                await redis.set(key, payload, ex=QUEUE_SECONDS)
                submitted = True
                job = await redis.enqueue_job("execute_command", command_id, _job_id=f"sandbox:{command_id}", _queue_name=queue, _expires=QUEUE_SECONDS)
                if job is None:
                    raise RuntimeError("Duplicate sandbox job")
            async with asyncio.timeout(QUEUE_SECONDS + SETUP_SECONDS + request.timeout + 20):
                result = await job.result(poll_delay=0.2)
            if result.pop("command_id") != command_id:
                raise RuntimeError("Mismatched command result")
            received = True
            return result
        finally:
            await discard_request(redis, key)
            if submitted and not received and isinstance(request, ExecutionRequest) and config.sandbox_provider == "docker":
                from backend.sandbox import docker_runtime

                try:
                    async with asyncio.timeout(3):
                        await docker_runtime.cancel_request(request)
                except Exception:
                    logger.warning("Could not request cancellation of Docker command %s", command_id, exc_info=True)
