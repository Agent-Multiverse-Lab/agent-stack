"""独立 ARQ 消费者。仅加载执行资源，无 Agent 启动、迁移或 Run 清理逻辑。"""

import logging
from weakref import WeakValueDictionary

from arq.connections import RedisSettings
from arq.worker import Worker

from server.sandbox import service
from server.sandbox.providers.cube.provider_service import SandboxProviderService
from src.configs import config
from src.database import postgres_manager
from src.sandbox.transport import (
    QUEUE_SECONDS,
    RESULT_SECONDS,
    SETUP_SECONDS,
    ExecutionRequest,
    codec,
    deserialize,
    request_key,
    serialize,
)

logger = logging.getLogger(__name__)


async def startup(ctx: dict) -> None:
    codec()
    if not config.cube_template_id or not config.database_url:
        raise RuntimeError("Sandbox Service requires CUBE_TEMPLATE_ID and DATABASE_URL")
    ctx["provider"] = SandboxProviderService()
    ctx["locks"] = WeakValueDictionary()


async def shutdown(ctx: dict) -> None:
    try:
        await ctx["provider"].shutdown_async()
    finally:
        await postgres_manager.dispose()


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
        return await service.execute(request, provider=ctx["provider"], locks=ctx["locks"])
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
