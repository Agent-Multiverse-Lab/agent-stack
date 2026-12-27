"""Dashboard 区间、审计和隐私边界，使用内存数据库。"""

import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import AgentSession, Message, ToolCall, User
from backend.services.agent_service.dashboard_usage import usage_stats
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter

START = datetime(2026, 12, 24, tzinfo=UTC)
END = START + timedelta(days=3)
USAGE = {"input_tokens": 13, "output_tokens": 8, "total_tokens": 21}


class DashboardUsageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            create_test_tables(conn)
        self.session = Session(engine)
        self.addCleanup(self.session.close)
        self.db = AsyncSessionAdapter(self.session)
        self.db.execute = AsyncMock(wraps=self.db.execute)

    def seed(self):
        for index, when in enumerate([START, END, START - timedelta(seconds=1)]):
            uid = f"private-{index}"
            self.session.add(User(uid=uid, email=f"{uid}@example.com", password_hash="private", created_at=when))
            self.session.add(AgentSession(
                id=index + 1, uid=uid, thread_id=uid, title="private", agent_id="agent",
                created_at=when, deleted_at=END if index == 1 else None,
            ))

    def message(self, role, when=START, session_id=1, **kwargs):
        row = Message(role=role, created_at=when, agent_session_id=session_id, content="private", **kwargs)
        self.session.add(row)
        return row

    def tool(self, name, status="completed", when=START, started=True, session_id=1):
        return self.message(
            "tool", when, session_id, message_type="tool_audit", started_at=when if started else None,
            execution_status=status, msg_metadata={"tool_name": name, "input": "private"}, operation_id=f"op-{name}",
        )

    async def test_empty_zero_fill_and_range_limit(self):
        for days in (0, 91):
            with self.assertRaises(ValueError):
                await usage_stats(self.db, START, START + timedelta(days=days))
        stats = await usage_stats(self.db, START, START + timedelta(days=90))
        self.assertEqual(90, len(stats.daily))
        self.assertEqual((0, 0, 0, []), (stats.active_users, stats.total_tokens, stats.total_sessions, stats.tools.top))
        self.assertEqual(5, self.db.execute.await_count)

    async def test_messages_and_active_users(self):
        self.seed()
        self.message("user", message_type="image")
        self.message("user", END - timedelta(seconds=1))
        self.message("user", END)
        self.message("human", session_id=3)
        self.message("ai", message_type="agent_state")
        self.message("assistant")
        self.message("user", session_id=2)
        for status in ("queued", "rejected", "cancelled", "failed"):
            self.message("user", status=status)
        stats = await usage_stats(self.db, START, END)
        self.assertEqual((3, 1, 2), (stats.total_users, stats.new_users, stats.active_users))
        self.assertEqual((2, 1, 4), (stats.total_sessions, stats.new_sessions, stats.messages))
        self.assertEqual([2, 0, 1], [d.active_users for d in stats.daily])
        self.assertEqual([1, 0, 0], [d.new_sessions for d in stats.daily])
        self.assertEqual(0, stats.model_calls)
        self.assertNotIn("private", stats.model_dump_json())

    async def test_app_end_users_count_towards_workload_only(self):
        self.session.add(User(
            uid="app-client", email="app-user:client", password_hash="!", is_active=False, is_app_user=True, created_at=START,
        ))
        self.session.add(AgentSession(
            id=1, uid="app-client", thread_id="app-thread", title="app", agent_id="agent", created_at=START,
        ))
        self.message("user")
        stats = await usage_stats(self.db, START, END)
        self.assertEqual((0, 0, 0), (stats.total_users, stats.new_users, stats.active_users))
        self.assertEqual((1, 1), (stats.new_sessions, stats.messages))

    async def test_promoted_output_and_incomplete_reports(self):
        self.seed()
        for operation, usage in enumerate([None, {}, *[dict(USAGE, total_tokens=value) for value in (-1, True, "21", 1.1, 10**20)]]):
            self.message("assistant", message_type="model_audit", operation_id=str(operation), execution_status="completed", usage=usage)
        self.message("assistant", message_type="model_audit", operation_id="other", execution_status="failed", usage=USAGE)
        self.message("assistant", message_type="model_audit", operation_id="final", execution_status="completed", usage=USAGE)
        self.message("ai", message_type="text", operation_id="final", execution_status="completed", usage=USAGE)
        self.message("assistant", END, message_type="model_audit", operation_id="future", execution_status="completed", usage=USAGE)
        self.message("assistant", session_id=2, message_type="model_audit", operation_id="hidden", execution_status="completed", usage=USAGE)
        stats = await usage_stats(self.db, START, END)
        self.assertEqual((9, 1, 1), (stats.model_calls, stats.reported_calls, stats.messages))
        self.assertEqual((13, 8, 21), (stats.input_tokens, stats.output_tokens, stats.total_tokens))
        self.assertEqual([21, 0, 0], [point.total_tokens for point in stats.daily])

    async def test_tools_only_count_started_audits(self):
        self.seed()
        self.tool("search")
        self.tool("search", "failed", START + timedelta(days=1))
        self.tool("private body", "running")
        self.tool("blocked", started=False)
        self.tool("hidden", session_id=2)
        self.tool("future", when=END)
        self.message("ai").tool_calls.append(ToolCall(tool_name="search", tool_call_id="op-search", status="success", created_at=START))
        stats = await usage_stats(self.db, START, END)
        self.assertEqual([2, 1, 0], [point.tool_calls for point in stats.daily])
        tools = stats.tools
        self.assertEqual((3, 1, 1), (tools.total_calls, tools.successful_calls, tools.failed_calls))
        self.assertEqual([("search", 2), ("unknown", 1)], [(row.name, row.calls) for row in tools.top])
        self.assertNotIn("private", stats.model_dump_json())

    async def test_top_ten_does_not_cap_totals_or_issue_per_tool_queries(self):
        self.seed()
        for i in range(20):
            self.tool(f"tool{i:02}")
        stats = await usage_stats(self.db, START, END)
        self.assertEqual(20, stats.tools.total_calls)
        self.assertEqual([f"tool{i:02}" for i in range(10)], [row.name for row in stats.tools.top])
        self.assertEqual(5, self.db.execute.await_count)
