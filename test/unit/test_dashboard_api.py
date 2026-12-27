"""全站统计的 HTTP 权限、查询上限与响应边界。"""

import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.middleware import AuthMiddleware
from backend.api.router import api_router
from backend.configs import config
from backend.infrastructure.database import Agent, AgentSession, User, get_db
from backend.services.identity_service.auth import create_access_token
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter

PATH = "/api/dashboard/stats"


class DashboardApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            create_test_tables(conn)
        self.session = Session(engine, expire_on_commit=False)
        self.addCleanup(self.session.close)
        self.db = AsyncSessionAdapter(self.session)
        self.db.execute = AsyncMock(wraps=self.db.execute)
        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.include_router(api_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")
        self.addAsyncCleanup(self.client.aclose)
        self.enterContext(patch.object(config, "admin_emails", "admin@example.test"))
        self.enterContext(patch.object(config, "jwt_secret", "offline-dashboard-tests"))
        self.auth = {}
        for i, role in enumerate(["admin", "member"], start=1):
            user = User(id=i, uid=f"private-{role}", email=f"{role}@example.test", password_hash="private")
            self.session.add(user)
            token = create_access_token(i, user.uid, user.email, password_hash=user.password_hash)
            self.auth[role] = {"Authorization": f"Bearer {token}"}
        self.session.commit()

    async def test_access_and_range_checks_precede_statistics(self):
        self.assertEqual(401, (await self.client.get(PATH)).status_code)
        self.assertEqual(403, (await self.client.get(PATH, headers=self.auth["member"])).status_code)
        for days in ("0", "-1", "91", "abc"):
            response = await self.client.get(PATH, headers=self.auth["admin"], params={"days": days})
            self.assertEqual(422, response.status_code)
        self.db.execute.assert_not_awaited()
        # 部署管理员没有知识库超级管理员身份，旧接口继续独立鉴权。
        legacy = await self.client.get(f"{PATH}/knowledge", headers=self.auth["admin"])
        self.assertEqual(403, legacy.status_code)

    async def test_admin_stats_have_bounded_cost_and_no_private_fields(self):
        now = datetime.now(UTC)
        for i in range(10):
            self.session.add(Agent(slug=f"a{i}", name=f"Role {i}", backend_id="private-backend"))
            self.session.add(AgentSession(
                thread_id=f"private-thread-{i}", title="private-title", uid="private-member",
                agent_id=f"a{i}", created_at=now, config_snapshot={"secret": "private-value"},
            ))
        self.session.add_all([
            AgentSession(thread_id="private-deleted", uid="private-member", title="private", agent_id="a0", deleted_at=now),
            AgentSession(thread_id="private-old", uid="private-member", title="private", agent_id="a0", created_at=now - timedelta(days=15)),
        ])
        self.session.commit()
        for days in (14, 90):
            self.db.execute.reset_mock()
            response = await self.client.get(PATH, headers=self.auth["admin"], params={} if days == 14 else {"days": days})
            self.assertEqual(200, response.status_code)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertNotIn("private", response.text)
            self.assertNotIn("@example", response.text)
            data = response.json()
            first, last = date.fromisoformat(data["start_date"]), date.fromisoformat(data["end_date"])
            self.assertEqual(days, (last - first).days + 1)
            self.assertEqual(days, len(data["usage"]["daily"]))
            self.assertEqual(10 if days == 14 else 11, data["usage"]["new_sessions"])
            self.assertEqual(8, len(data["agents"]))
            self.assertEqual({"name": "Role 0", "sessions": 1 if days == 14 else 2}, data["agents"][0])
            self.assertEqual(0, data["knowledge"]["total_files"])
            self.assertEqual(9, self.db.execute.await_count)
