"""账户消息活动的访问边界和上海日历日统计。"""

import unittest
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.identity.auth import router
from backend.infrastructure.database import AgentSession, Message, get_db
from test.support.sqlite import AsyncSessionAdapter

PATH = "/api/auth/me/message-activity"
NOW = datetime(2026, 12, 30, 17, tzinfo=UTC)  # 上海 12 月 31 日 01:00


class AccountActivityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        AgentSession.__table__.create(engine)
        Message.__table__.create(engine)
        self.session = self.enterContext(Session(engine))

        async def database():
            yield AsyncSessionAdapter(self.session)

        self.app = FastAPI()
        self.app.include_router(router, prefix="/api")
        self.app.dependency_overrides[get_db] = database
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
        ))
        clock = self.enterContext(patch("backend.api.router.identity.activity.datetime"))
        clock.now.return_value = NOW

    async def test_requires_authentication(self):
        response = await self.client.get(PATH)
        self.assertEqual(response.status_code, 401)

    async def test_counts_only_current_account_messages_in_shanghai_calendar_window(self):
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

        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="alice")
        response = await self.client.get(PATH, params={"uid": "bob", "days": 1})
        self.assertEqual(response.status_code, 200)
        expected = [
            {"date": (date(2026, 1, 1) + timedelta(days=i)).isoformat(), "message_count": 0}
            for i in range(365)
        ]
        expected[0]["message_count"] = 1
        expected[-2]["message_count"] = 1
        expected[-1]["message_count"] = 2
        self.assertEqual(response.json(), {"daily_message_counts": expected})

        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="new")
        empty = await self.client.get(PATH)
        counts = empty.json()["daily_message_counts"]
        self.assertEqual(len(counts), 365)
        self.assertTrue(all(day["message_count"] == 0 for day in counts))
