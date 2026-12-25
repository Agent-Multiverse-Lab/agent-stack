"""不同服务进程通过 PostgreSQL 事务锁串行申请同一 Docker 容器池的名额。"""

import os
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import patch

import httpx
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.configs import config
from backend.sandbox.providers.docker.client import DockerClient
from backend.sandbox.providers.docker.provider import DockerCapacityError, DockerProvider
from test.integration.services.test_sandbox_docker import Engine


class DockerCapacityPostgresTest(IsolatedAsyncioTestCase):
    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_container_admission_waits_for_another_worker_transaction(self):
        engine = create_async_engine(os.environ["SANDBOX_TEST_POSTGRES_URL"])
        self.addAsyncCleanup(engine.dispose)
        sessions = async_sessionmaker(engine)
        self.enterContext(patch.object(config, "sandbox_container_max_containers", 1))
        docker = Engine()

        def worker():
            client = DockerClient("/test.sock", transport=httpx.MockTransport(docker.handle))
            self.addAsyncCleanup(client.close)
            return DockerProvider(client=client)

        first, second = worker(), worker()
        async with sessions.begin() as db:
            await first._find_or_create("r1", "/workspace", "/skill", "alice", None, db)
            # 第二个连接须等第一个事务结束后才能清点容器，不能直接抢占或提前返回满额。
            with self.assertRaises(DBAPIError) as blocked:
                async with sessions.begin() as other:
                    await other.execute(text("SET LOCAL lock_timeout = '100ms'"))
                    await second._find_or_create("r2", "/workspace", "/skill", "bob", None, other)
            self.assertEqual(blocked.exception.orig.sqlstate, "55P03")
        with self.assertRaises(DockerCapacityError):
            async with sessions.begin() as db:
                await second._find_or_create("r2", "/workspace", "/skill", "bob", None, db)
        self.assertEqual(len(docker.containers), 1)
