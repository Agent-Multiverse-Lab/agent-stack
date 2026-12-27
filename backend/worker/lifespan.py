import asyncio

import backend.services.agent_service.buildin as agent
from backend.configs import config
from backend.infrastructure.database import postgres_manager
from backend.infrastructure.observability import logger
from backend.services.agent_service.collaboration.runtime import reconcile_stopped_trees
from backend.services.agent_service.execution.cancellation_cleanup import reconcile_checkpoints
from backend.services.agent_service.execution.runtime_cleanup import reconcile_pending_runtime_cleanups
from backend.services.agent_service.execution.scheduler import (
    recover_ready_queued_requests,
)
from backend.services.agent_service.library import discover_agents
from backend.services.agent_service.repositories import AgentRepository
from backend.services.agent_service.schedules import claim_and_dispatch_due_jobs, recover_scheduled_dispatches
from backend.worker.health import HEALTH_TTL_SECONDS, RECONCILE_SECONDS, health_key
from backend.worker.lease import (
    reconcile_expired_run_leases,
    recover_cooperation_waits,
    recover_unclaimed_pending_runs,
)
from backend.worker.scheduler import run_scheduler

LEASE_REAPER_CTX_KEY = "lease_reaper"


async def ensure_agents_exist() -> None:
    """使用 AgentLibrary 预设补齐缺失记录，保留数据库中的已有配置。"""
    definitions = discover_agents().values()
    for definition in definitions:
        agent_class = agent.get_agent_class(definition.backend_id)
        definition.validate_context(agent_class.agent_context)
    async with postgres_manager.get_async_session_context() as session:
        repository = AgentRepository(session)
        for definition in definitions:
            await repository.ensure_agent(definition=definition)
    logger.info("已注册 Agent %s", ", ".join(item.slug for item in definitions))


async def worker_startup(ctx) -> None:
    """初始化 worker 数据库资源，并单点确保表和固定 Agent 注册。"""

    try:
        await postgres_manager.initialize()
        await postgres_manager.ensure_tables_exist()
        await postgres_manager.setup_langgraph_persistence()
        await ensure_agents_exist()
        await reconcile_once(ctx["redis"])
        ctx[LEASE_REAPER_CTX_KEY] = asyncio.create_task(_run_lease_reaper(ctx["redis"]))
        if config.enable_run_queue:
            ctx["agent_scheduler"] = asyncio.create_task(run_scheduler())
    except Exception:
        logger.exception("Worker 启动资源初始化失败")
        await postgres_manager.dispose()
        raise


async def worker_shutdown(ctx) -> None:
    """释放 Worker 自己持有的 PostgreSQL 资源。"""

    for key in ("agent_scheduler", LEASE_REAPER_CTX_KEY):
        task = ctx.pop(key, None) if isinstance(ctx, dict) else None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    await postgres_manager.dispose()


async def reconcile_once(redis) -> bool:
    """启动和周期调用共享顺序。某一阶段失效不阻断后续独立恢复。"""
    phases = [
        ("expired_leases", reconcile_expired_run_leases),
        ("runtime_cleanup", reconcile_pending_runtime_cleanups),
        ("stopped_trees", reconcile_stopped_trees),
        ("checkpoints", reconcile_checkpoints),
        ("cooperation_waits", recover_cooperation_waits),
        ("pending_runs", recover_unclaimed_pending_runs),
        ("queued_requests", recover_ready_queued_requests),
    ]
    if config.enable_run_queue:
        phases.extend([
            ("scheduled_dispatches", recover_scheduled_dispatches),
            ("due_jobs", claim_and_dispatch_due_jobs),
        ])

    healthy = True
    for name, operation in phases:
        try:
            await operation()
        except Exception:
            healthy = False
            logger.exception("Agent 恢复阶段失败：phase=%s", name)
    if healthy:
        try:
            await redis.set(health_key(), "ok", ex=HEALTH_TTL_SECONDS)
        except Exception:
            logger.exception("无法发布 Worker 巡检状态")
            return False
    return healthy


async def _run_lease_reaper(redis) -> None:
    while True:
        await asyncio.sleep(RECONCILE_SECONDS)
        await reconcile_once(redis)
