"""任务中心和定时请求的 PostgreSQL 事务、归属和 HTTP 回归。"""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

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
    ModelProvider,
    User,
)
from backend.services.agent_service.execution import requests as request_service
from backend.services.knowledge_service import operations as knowledge_service
from backend.services.knowledge_service import task_execution
from test.support.schema import create_test_tables

TEST_URL = os.getenv("TASK_TEST_POSTGRES_URL") or os.getenv("SANDBOX_TEST_POSTGRES_URL")


@unittest.skipUnless(TEST_URL, "requires dedicated PostgreSQL")
class TaskCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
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
                    enabled_models=[{"model_id": "model"}],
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
        self.enterContext(patch.object(task_execution, "get_session_maker", return_value=self.sessions))
        self.enterContext(patch.object(config, "enable_run_queue", True))
        self.storage = SimpleNamespace(
            aupload_file=AsyncMock(), adownload_file=AsyncMock(return_value=b"hello"), adelete_file=AsyncMock()
        )
        self.enterContext(patch.object(knowledge_service, "get_storage", return_value=self.storage))
        self.enqueue = self.enterContext(
            patch.object(request_service, "enqueue_agent_run", new_callable=AsyncMock)
        )

        async def session():
            async with self.sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(task_router)
        app.include_router(schedule_router)
        app.include_router(knowledge_router)
        self.uid = "owner"
        app.dependency_overrides[get_db] = session
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid=self.uid)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def upload(self, auto_parse=True, name="demo.txt"):
        response = await self.client.post(
            "/knowledge/bases/kb/files",
            files={"file": (name, b"hello")},
            data={} if auto_parse else {"auto_parse": "false"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()
