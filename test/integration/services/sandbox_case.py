"""沙箱服务测试共用的独立 PostgreSQL schema 和测试配置。"""

import os
from unittest import IsolatedAsyncioTestCase, skipUnless
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.configs import config
from test.support.schema import create_test_tables, use_postgres_sessions

POSTGRES = os.getenv("SANDBOX_TEST_POSTGRES_URL")
REDIS = os.getenv("SANDBOX_TEST_REDIS_URL")


@skipUnless(POSTGRES and REDIS, "需要独立的 PostgreSQL 和 Redis")
class SandboxCase(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        schema = "sandbox_" + uuid4().hex
        self.engine = create_async_engine(POSTGRES, connect_args={"server_settings": {"search_path": schema}})
        self.addAsyncCleanup(self.engine.dispose)

        async def drop_schema():
            async with self.engine.begin() as db:
                await db.execute(DropSchema(schema, cascade=True))

        async with self.engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
            await conn.run_sync(create_test_tables)
        self.addAsyncCleanup(drop_schema)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.enterContext(use_postgres_sessions(self.sessions))
        self.configure(redis_url=REDIS)

    def configure(self, **settings):
        for name, value in settings.items():
            self.addCleanup(setattr, config, name, getattr(config, name))
            setattr(config, name, value)
