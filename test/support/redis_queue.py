"""每个用例使用单独的 ARQ 队列，只清理自己创建的键。"""

import os
import unittest
from contextlib import asynccontextmanager
from uuid import uuid4

from arq.connections import ArqRedis
from arq.constants import job_key_prefix

from backend.configs import config
from backend.infrastructure.queue import agent_runs
from backend.infrastructure.storage import close_async_redis_client, create_arq_pool
from backend.services.agent_service.execution.runs import read_agent_run_events


@unittest.skipUnless(os.getenv("SANDBOX_TEST_REDIS_URL"), "需要独立的 Redis 测试库")
class RedisQueueTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertEqual(config.redis_url, os.environ["SANDBOX_TEST_REDIS_URL"])
        self.queue = f"test-queue:{uuid4().hex}"
        self.pool = await create_arq_pool()
        self.addAsyncCleanup(self.pool.aclose)
        self.addAsyncCleanup(close_async_redis_client)
        self.addAsyncCleanup(self.clear_queue)
        self.addCleanup(setattr, config, "arq_queue_name", config.arq_queue_name)
        self.addCleanup(setattr, agent_runs, "_arq_pool", agent_runs._arq_pool)
        config.arq_queue_name = self.queue
        agent_runs._arq_pool = self.pool

    @asynccontextmanager
    async def unavailable_queue(self):
        """在队列连接不可用时，保留 Redis 事件流与业务数据库。"""
        offline = ArqRedis(unix_socket_path=f"/tmp/missing-redis-{uuid4()}.sock")
        previous = agent_runs._arq_pool
        agent_runs._arq_pool = offline
        try:
            yield
        finally:
            agent_runs._arq_pool = previous
            await offline.aclose()

    async def clear_queue(self):
        jobs = await self.pool.zrange(self.queue, 0, -1)
        await self.pool.delete(self.queue, *(job_key_prefix + job.decode() for job in jobs))

    async def assert_jobs(self, *run_ids):
        jobs = await self.pool.zrange(self.queue, 0, -1)
        self.assertEqual(jobs, [f"run:{run_id}".encode() for run_id in run_ids])

    def track_stream(self, run_id):
        self.addAsyncCleanup(
            self.pool.delete, agent_runs.queue_event_stream_key(run_id),
            f"run:seq:{run_id}", agent_runs.agent_run_cancel_key(run_id),
        )
        return run_id

    async def events(self, run_id):
        return [event for _, event in await read_agent_run_events(run_id, block_ms=10)]
