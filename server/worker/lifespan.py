import asyncio

import src.agents.buildin as agent
from server.service.agent_run_request_queue_service import (
    recover_ready_queued_requests,
)
from server.worker.lease import (
    reconcile_expired_run_leases,
    recover_unclaimed_pending_runs,
)
from src.agents.backends.sandbox import init_sandbox_provider, shutdown_sandbox_provider
from src.agents.library.leader import LEADER_AGENT
from src.agents.library.subagents import SUBAGENTS
from src.database import postgres_manager
from src.database.repositories import AgentRepository
from src.utils import logger

LEASE_REAPER_INTERVAL_SECONDS = 30.0
LEASE_REAPER_CTX_KEY = "lease_reaper"


async def ensure_agents_exist() -> None:
    """使用 AgentLibrary 预设补齐缺失记录，保留数据库中的已有配置。"""
    agents = (LEADER_AGENT,)
    subagents = SUBAGENTS
    definitions = (*agents, *subagents)
    if len({item.slug for item in definitions}) != len(definitions):
        raise ValueError("预定义 Agent slug 重复")
    for definition in definitions:
        agent_class = agent.get_agent_class(definition.backend_id)
        definition.validate_context(agent_class.agent_context)
    async with postgres_manager.get_async_session_context() as session:
        repository = AgentRepository(session)
        for definition in agents:
            await repository.ensure_agent(
                definition=definition,
                role="orchestrator",
                internal_only=False,
            )
        for definition in subagents:
            await repository.ensure_agent(
                definition=definition,
                role="subagent",
                internal_only=True,
            )
    logger.info(
        "Agent 注册：top=%s, subagents=%s",
        ", ".join(item.slug for item in agents),
        ", ".join(item.slug for item in subagents),
    )


async def worker_startup(ctx) -> None:
    """初始化 worker 数据库资源，并单点确保表和固定 Agent 注册。"""

    init_sandbox_provider()
    try:
        await postgres_manager.initialize()
        await postgres_manager.ensure_tables_exist()
        await postgres_manager.setup_langgraph_persistence()
        await ensure_agents_exist()
        await reconcile_expired_run_leases(terminate_active=True)
        await recover_unclaimed_pending_runs()
        await recover_ready_queued_requests()
        ctx[LEASE_REAPER_CTX_KEY] = asyncio.create_task(_run_lease_reaper())
    except Exception:
        logger.exception("Worker 启动资源初始化失败")
        await postgres_manager.dispose()
        await shutdown_sandbox_provider()
        raise


async def worker_shutdown(ctx) -> None:
    """释放 Worker 自己持有的 PostgreSQL 和 Sandbox 资源。"""

    reaper = ctx.pop(LEASE_REAPER_CTX_KEY, None) if isinstance(ctx, dict) else None
    if reaper is not None:
        reaper.cancel()
        await asyncio.gather(reaper, return_exceptions=True)
    await shutdown_sandbox_provider()
    await postgres_manager.dispose()


async def _run_lease_reaper() -> None:
    """Worker 常驻任务：周期性收敛失联 Worker 遗留的 Run。"""

    while True:
        await asyncio.sleep(LEASE_REAPER_INTERVAL_SECONDS)
        try:
            await reconcile_expired_run_leases()
            await recover_unclaimed_pending_runs()
            await recover_ready_queued_requests()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Agent Run 租约巡检失败")
