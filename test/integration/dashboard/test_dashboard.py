"""全站统计的 HTTP 权限、查询上限与响应边界。"""

import unittest
from datetime import UTC, date, datetime, timedelta

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.api.middleware import AuthMiddleware
from backend.api.router import api_router
from backend.infrastructure.database import Agent, AgentSession, Message, User, get_db
from backend.services.agent_service.dashboard_usage import usage_stats
from backend.services.identity_service.auth import create_access_token
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter, configure_test_auth

PATH = "/api/dashboard/stats"


class DashboardCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            create_test_tables(conn)
        self.session = Session(engine, expire_on_commit=False)
        self.addCleanup(self.session.close)
        self.db = AsyncSessionAdapter(self.session)
        self.queries = []
        event.listen(engine, "before_cursor_execute", self.record_query)

    def record_query(self, conn, cursor, sql, *args):
        if sql.lstrip().upper().startswith("SELECT"):
            self.queries.append(sql)


class DashboardApiTests(DashboardCase):
    async def asyncSetUp(self):
        configure_test_auth(self, admin_emails="admin@example.test")
        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.include_router(api_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")
        self.addAsyncCleanup(self.client.aclose)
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
        # 只有已登录请求需要查用户，权限或参数失败时不执行统计查询。
        for sql in self.queries:
            self.assertIn("WHERE user.id = ?", sql)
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
            self.queries.clear()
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
            self.assertLessEqual(len(self.queries), 10, self.queries)  # 含一次鉴权


START = datetime(2026, 12, 24, tzinfo=UTC)
END = START + timedelta(days=3)
USAGE = {"input_tokens": 13, "output_tokens": 8, "total_tokens": 21}


class DashboardUsageTests(DashboardCase):
    def seed(self):
        for index, when in enumerate([START, END, START - timedelta(seconds=1)]):
            uid = f"private-{index}"
            self.session.add(User(uid=uid, email=f"{uid}@example.com", password_hash="private", created_at=when))
            self.session.add(AgentSession(
                id=index + 1, uid=uid, thread_id=uid, title="private", agent_id="agent",
                created_at=when, deleted_at=END if index == 1 else None,
            ))

    def message(self, role, when=START, session_id=1, **kwargs):
        content = "" if role == "tool" else "private"
        row = Message(role=role, created_at=when, agent_session_id=session_id, content=content, **kwargs)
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
        self.assertLessEqual(len(self.queries), 5, self.queries)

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
        self.message("ai", msg_metadata={"tool_calls": [{"name": "search", "id": "op-search", "args": {}}]})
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
        self.assertLessEqual(len(self.queries), 5, self.queries)
