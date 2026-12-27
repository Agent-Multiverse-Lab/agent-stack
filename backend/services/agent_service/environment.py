"""通过有沙箱投递权限的 Agent Worker 验证配置。"""

import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.queue.agent_runs import get_arq_pool
from backend.sandbox.transport import QUEUE_SECONDS, SETUP_SECONDS
from backend.services.agent_service.repositories.agent_env import EnvironmentChanged, read_environment


class ProbeUnavailable(Exception):
    """沙箱无法提供本次执行的有效结果。"""


async def verify_environment(db: AsyncSession, uid: str) -> tuple[int, dict[str, bool]]:
    """释放数据库连接后等待探测，结束时再次读取版本。"""
    saved = await read_environment(db, uid)
    if not saved.variables:
        return saved.revision, {}
    revision = saved.revision
    names = set(saved.variables)
    await db.commit()
    try:
        async with asyncio.timeout(QUEUE_SECONDS * 2 + SETUP_SECONDS + 45):
            queue = await get_arq_pool()
            job = await queue.enqueue_job("probe_agent_environment", uid, revision, _queue_name=config.arq_queue_name, _expires=QUEUE_SECONDS)
            matches = await job.result(poll_delay=0.2)
    except Exception as exc:
        raise ProbeUnavailable from exc
    if (await read_environment(db, uid)).revision != revision:
        raise EnvironmentChanged
    if not isinstance(matches, dict) or matches.keys() != names or any(type(value) is not bool for value in matches.values()):
        raise ProbeUnavailable
    return revision, matches
