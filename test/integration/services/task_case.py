"""任务中心和定时请求的 PostgreSQL 事务、归属和 HTTP 回归。"""

import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlalchemy.util import await_only

from backend.api.dependencies.auth import get_current_user
from backend.api.router.knowledge import knowledge_router
from backend.api.router.tasks.background_jobs import router as task_router
from backend.api.router.tasks.schedules import router as schedule_router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import (
    Agent,
    AgentSession,
    KnowledgeBase,
    KnowledgeTask,
    ModelProvider,
    User,
)
from backend.services.knowledge_service import task_execution
from test.support.object_storage import isolated_storage, knowledge_bucket
from test.support.redis_queue import RedisQueueTestCase
from test.support.schema import create_test_tables, use_postgres_sessions

TEST_URL = os.getenv("TASK_TEST_POSTGRES_URL") or os.getenv("SANDBOX_TEST_POSTGRES_URL")


@unittest.skipUnless(TEST_URL, "requires dedicated PostgreSQL")
class TaskCase(RedisQueueTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.storage = cls.enterClassContext(isolated_storage())

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bucket = self.enterContext(knowledge_bucket(self.storage))
        url = TEST_URL
        schema = "task_" + uuid4().hex
        admin = create_async_engine(url)
        self.addAsyncCleanup(admin.dispose)
        async with admin.begin() as conn:
            await conn.execute(CreateSchema(schema))

        async def cleanup():
            async with admin.begin() as conn:
                await conn.execute(DropSchema(schema, cascade=True))

        self.addAsyncCleanup(cleanup)
        self.engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
        self.addAsyncCleanup(self.engine.dispose)
        self.sync_sessions = sessionmaker()
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, sync_session_class=self.sync_sessions)
        self.enterContext(use_postgres_sessions(self.sessions))
        async with self.engine.begin() as conn:
            await conn.run_sync(create_test_tables)
        async with self.sessions.begin() as db:
            db.add(User(uid="owner", email="owner@test", password_hash="test"))
            db.add(Agent(slug="leader", backend_id="leader", name="Leader", internal_only=False))
            db.add(
                ModelProvider(
                    provider_id="test",
                    name="test",
                    protocol="openai_compatible",
                    base_url="http://unused",
                    is_enabled=True,
                    enabled_models=[{"model_id": "model"}, {"model_id": "embed", "category": "embedding"}],
                )
            )
            await db.flush()
            db.add(
                AgentSession(
                    thread_id="thread",
                    agent_id="leader",
                    uid="owner",
                    title="Thread",
                    agent_session_metadata={"model_spec": "test:model"},
                )
            )
            db.add(KnowledgeBase(uid="owner", kb_id="kb", name="Knowledge"))
        self.addCleanup(setattr, config, "enable_run_queue", config.enable_run_queue)
        config.enable_run_queue = True

        async def session():
            async with self.sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(task_router)
        app.include_router(schedule_router)
        app.include_router(knowledge_router)
        self.uid = "owner"
        app.dependency_overrides[get_db] = session
        app.dependency_overrides[get_current_user] = lambda: User(uid=self.uid)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    @asynccontextmanager
    async def pause_at_stage(self, stage):
        """任务提交指定进度后，给另一事务留出取消或删除的窗口。"""
        reached, resume = asyncio.Event(), asyncio.Event()

        def committed(session):
            if not reached.is_set() and any(
                isinstance(row, KnowledgeTask) and row.stage == stage for row in session.identity_map.values()
            ):
                reached.set()
                await_only(resume.wait())

        event.listen(self.sync_sessions, "after_commit", committed)
        try:
            async with asyncio.timeout(15), asyncio.TaskGroup() as group:
                worker = group.create_task(task_execution.work_once())
                try:
                    await reached.wait()
                    yield
                finally:
                    resume.set()
            self.assertTrue(worker.result())
        finally:
            event.remove(self.sync_sessions, "after_commit", committed)

    async def upload(self, auto_parse=True, name="demo.txt", content=b"hello"):
        response = await self.client.post(
            "/knowledge/bases/kb/files",
            files={"file": (name, content)},
            data={} if auto_parse else {"auto_parse": "false"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()
