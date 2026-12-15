"""Agent Worker 调度循环，多个进程共享数据库中的到期计划。"""

import asyncio
from datetime import UTC, datetime

from backend.agents.services.schedule_service import fire_one
from backend.database import get_session_maker
from backend.utils import logger


async def run_scheduler():
    while True:
        try:
            async with get_session_maker()() as db:
                if await fire_one(db, datetime.now(UTC)):
                    continue
        except Exception:
            logger.exception("定时请求派发异常，稍后再次检查到期计划")
        await asyncio.sleep(5)
