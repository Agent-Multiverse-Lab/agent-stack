"""账户消息活动的访问边界和上海日历日统计。"""

import unittest
from datetime import UTC, date, datetime, timedelta

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.middleware.auth import AuthMiddleware
from backend.api.router.identity.auth import router
from backend.infrastructure.database import AgentSession, Message, User, get_db
from backend.services.agent_service.repositories import AgentMessageRepository
from backend.services.identity_service.auth import create_access_token
from test.support.sqlite import AsyncSessionAdapter, configure_test_auth

PATH = "/api/auth/me/message-activity"
NOW = datetime(2026, 12, 30, 17, tzinfo=UTC)  # 上海 12 月 31 日 01:00


class AccountActivityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        configure_test_auth(self)
        User.__table__.create(engine)
        AgentSession.__table__.create(engine)
        Message.__table__.create(engine)
        self.session = self.enterContext(Session(engine))

        self.db = AsyncSessionAdapter(self.session)
        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))

    def login(self, uid):
        user = User(uid=uid, email=f"{uid}@test.local", password_hash="unused")
        self.session.add(user)
        self.session.commit()
        token = create_access_token(user.id, uid, user.email, password_hash=user.password_hash)
        return {"Authorization": f"Bearer {token}"}

    async def test_shanghai_calendar_window_and_message_types(self):
        for key, uid in enumerate(("alice", "bob", "alice"), start=1):
            self.session.add(AgentSession(
                id=key, uid=uid, thread_id=f"thread-{key}", agent_id="agent", title="test",
                deleted_at=NOW if key == 3 else None,
            ))
        first_midnight = datetime(2025, 12, 31, 16, tzinfo=UTC)
        today_midnight = NOW - timedelta(hours=1)
        for session_id, role, kind, created_at in (
            (1, "user", "text", first_midnight - timedelta(seconds=1)),
            (1, "user", "text", first_midnight),
            (1, "ai", "text", today_midnight - timedelta(seconds=1)),
            (1, "assistant", "model_audit", today_midnight),
            (1, "tool", "tool_audit", today_midnight),
            (1, "ai", "agent_state", today_midnight),
            (1, "system", "text", today_midnight),
            (1, "user", "text", NOW),
            (2, "user", "text", today_midnight),
            (3, "user", "text", today_midnight),
        ):
            self.session.add(Message(
                agent_session_id=session_id, role=role, message_type=kind, created_at=created_at,
            ))
        self.session.commit()

        counts = await AgentMessageRepository(self.db).count_daily_activity(uid="alice", days=365, as_of=NOW)
        expected = {date(2026, 1, 1) + timedelta(days=i): 0 for i in range(365)}
        expected[date(2026, 1, 1)] = 1
        expected[date(2026, 12, 30)] = 1
        expected[date(2026, 12, 31)] = 2
        self.assertEqual(counts, expected)

    async def test_activity_uses_authenticated_account_and_fixed_window(self):
        self.assertEqual((await self.client.get(PATH)).status_code, 401)
        alice = self.login("alice")
        bob = self.login("bob")
        self.session.add(AgentSession(id=1, uid="alice", thread_id="thread", agent_id="agent", title="test"))
        self.session.add(Message(
            agent_session_id=1, role="user", message_type="text", created_at=datetime.now(UTC) - timedelta(days=1),
        ))
        self.session.commit()
        response = await self.client.get(PATH, headers=alice, params={"uid": "bob", "days": 1})
        self.assertEqual(response.status_code, 200)
        days = response.json()["daily_message_counts"]
        self.assertEqual(len(days), 365)
        self.assertEqual(sum(day["message_count"] for day in days), 1)
        empty = await self.client.get(PATH, headers=bob)
        counts = empty.json()["daily_message_counts"]
        self.assertEqual(len(counts), 365)
        self.assertTrue(all(day["message_count"] == 0 for day in counts))
