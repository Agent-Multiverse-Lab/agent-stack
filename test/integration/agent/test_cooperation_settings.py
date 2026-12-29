"""通过实际路由和独立事务验证管理员协作设置。"""

import unittest
from importlib import import_module
from types import SimpleNamespace

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.agents.management import agent_router
from backend.configs import config
from backend.infrastructure.database import get_db
from test.support.sqlite import AsyncSessionAdapter, configure_test_auth

PATH = "/api/agent/settings/cooperation"
LIMITS = {"max_cooperation_depth": 0, "max_cooperation_concurrency": 1}


class CooperationSettingsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        self.migration = import_module("migrate.versions.0054_cooperation_settings")
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            self.migration.upgrade()
        configure_test_auth(self, admin_emails="admin@example.test")
        self.addCleanup(setattr, config, "max_cooperation_depth", config.max_cooperation_depth)
        self.addCleanup(setattr, config, "max_cooperation_concurrency", config.max_cooperation_concurrency)
        config.max_cooperation_depth = 3
        config.max_cooperation_concurrency = 7
        self.user = SimpleNamespace(email="admin@example.test")

        async def database():
            with Session(self.engine) as session, session.begin():
                yield AsyncSessionAdapter(session)

        self.app = FastAPI()
        self.app.include_router(agent_router, prefix="/api")
        self.app.dependency_overrides[get_db] = database
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
        ))

    async def test_admin_required_for_all_actions(self):
        self.user.email = "member@example.test"
        for status in (403, 401):
            for method in ("GET", "PUT", "DELETE"):
                response = await self.client.request(method, PATH, json=LIMITS if method == "PUT" else None)
                self.assertEqual(response.status_code, status)
            self.app.dependency_overrides.pop(get_current_user, None)

    async def test_override_survives_new_sessions_and_reset_reads_current_defaults(self):
        defaults = {"max_cooperation_depth": 3, "max_cooperation_concurrency": 7, "overridden": False}
        self.assertEqual((await self.client.get(PATH)).json(), defaults)
        for depth in (0, 1):
            limits = {**LIMITS, "max_cooperation_depth": depth}
            result = await self.client.put(PATH, json=limits)
            self.assertEqual(result.json(), {**limits, "overridden": True})
            self.assertEqual((await self.client.get(PATH)).json(), result.json())
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            self.migration.upgrade()
        self.assertEqual((await self.client.get(PATH)).json()["max_cooperation_depth"], 1)
        config.max_cooperation_depth = 4
        reset = await self.client.delete(PATH)
        self.assertEqual(reset.json(), {**defaults, "max_cooperation_depth": 4})
        config.max_cooperation_depth = 3
        self.assertEqual((await self.client.get(PATH)).json(), defaults)
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            self.migration.downgrade()
            self.assertFalse(inspect(conn).has_table("cooperation_settings"))

    async def test_invalid_settings_never_replace_either_limit(self):
        await self.client.put(PATH, json=LIMITS)
        for payload in (
            {}, {"max_cooperation_depth": 2}, {**LIMITS, "overridden": False},
            *({**LIMITS, "max_cooperation_depth": value} for value in (-1, 0.5, "2", True, 2**31)),
            *({**LIMITS, "max_cooperation_concurrency": value} for value in (0, False, 1.5, 2**31)),
        ):
            response = await self.client.put(PATH, json=payload)
            self.assertEqual(response.status_code, 422, payload)
        self.assertEqual((await self.client.get(PATH)).json(), {**LIMITS, "overridden": True})
