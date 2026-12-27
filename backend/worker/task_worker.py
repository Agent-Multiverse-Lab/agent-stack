"""独立知识任务消费者。每个进程一次处理一个任务，多个进程跳过已锁行。"""

import asyncio

from backend.infrastructure.database import get_session_maker, postgres_manager
from backend.infrastructure.observability import logger
from backend.services.knowledge_service.cleanup import cleanup_once
from backend.services.knowledge_service.task_execution import work_once


async def _clean():
    while True:
        try:
            async with get_session_maker()() as db:
                if await cleanup_once(db):
                    continue
        except Exception:
            logger.exception("知识库清理执行异常，稍后重试")
        await asyncio.sleep(2)


async def run():
    try:
        await postgres_manager.initialize()
        async with asyncio.TaskGroup() as group:
            group.create_task(_clean())
            while True:
                try:
                    if await work_once():
                        continue
                except Exception:
                    logger.exception("知识任务执行异常，稍后重试")
                await asyncio.sleep(2)
    finally:
        await postgres_manager.dispose()


if __name__ == "__main__":
    asyncio.run(run())
