"""Agent Worker 调度循环，多个进程共享数据库中的到期计划。"""

import asyncio

from backend.infrastructure.observability import logger
from backend.services.agent_service.schedules import claim_and_dispatch_due_jobs


async def run_scheduler():
    while True:
        try:
            if await claim_and_dispatch_due_jobs() > 0:
                continue
        except Exception:
            logger.exception("定时请求派发异常，稍后再次检查到期计划")
        await asyncio.sleep(5)
