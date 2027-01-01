"""离线验证记忆的 HTTP、SQL 持久行、工具回执和跨会话模型请求。"""

import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.identity.auth import router
from backend.configs import config
from backend.infrastructure.database import Agent, AgentRun, AgentRunExecution, AgentSession, AgentSessionRelation, User, get_db
from backend.infrastructure.database.models import UserMemory
from backend.services.agent_service.buildin.leader.agent import LeaderAgent
from backend.services.agent_service.buildin.leader.context import LeaderAgentContext
from backend.services.agent_service.memory import is_memory_enabled, load_memory_prompt, remember_memory
from backend.services.agent_service.middlewares.memory_middleware import create_memory_middleware
from backend.services.extension_service.tools.builtin.memory import remember_memory as tool
from test.support.sqlite import AsyncSessionAdapter

PATH = "/api/auth/me/memory"


class UserMemoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(config, "save_dir", root))
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (User, UserMemory, Agent, AgentSession, AgentSessionRelation, AgentRun, AgentRunExecution):
            model.__table__.create(engine)
        self.db = self.enterContext(Session(engine))
        self.db.add_all(User(uid=uid, email=f"{uid}@example.com", password_hash="unused") for uid in ("alice", "bob"))
        self.db.add(Agent(slug="leader", name="Leader", backend_id="LeaderAgent", enabled=True, internal_only=False, agent_config={}))
        self.alice = self.new_run("alice", 1)
        self.bob = self.new_run("bob", 2)
        self.db.commit()

        async def session():
            with Session(engine) as db:
                yield AsyncSessionAdapter(db)
                db.commit()

        self.enterContext(patch("backend.services.agent_service.memory.session_context", asynccontextmanager(session)))
        self.enterContext(patch("backend.services.agent_service.middlewares.authorization.session_context", asynccontextmanager(session)))
        self.app = FastAPI()
        self.app.include_router(router, prefix="/api")
        self.app.dependency_overrides[get_db] = session
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
        ))

    def new_run(self, uid, key):
        ctx = LeaderAgentContext(uid=uid, thread_id=f"thread-{key}", run_id=f"r{key}", request_id=f"req-{key}")
        ctx.worker_id = "worker"
        ctx.agent_slug = "leader"
        lease = datetime.now(UTC) + timedelta(minutes=5)
        self.db.add(AgentSession(id=key, uid=uid, thread_id=ctx.thread_id, agent_id="leader", title="test"))
        self.db.add(AgentRun(
            id=ctx.run_id, uid=uid, agent_id="leader", thread_id=ctx.thread_id, agent_session_id=key,
            request_id=ctx.request_id, worker_id=ctx.worker_id, lease_expires_at=lease, agent_status="running",
        ))
        self.db.add(AgentRunExecution(
            id=f"e{key}", run_id=ctx.run_id, worker_id=ctx.worker_id, execution_no=1, status="running",
            lease_expires_at=lease,
        ))
        return ctx

    def login(self, uid):
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid=uid)

    async def test_owner_can_manage_disabled_memory_but_tools_cannot_write_or_read(self):
        self.assertEqual((await self.client.get(PATH)).status_code, 401)
        self.assertEqual((await self.client.post(PATH, json={"revision": 0, "content": "bad"})).status_code, 401)
        self.login("alice")
        empty = {"revision": 0, "enable_memory": True, "content": ""}
        self.assertEqual((await self.client.get(PATH)).json(), empty)
        self.assertTrue(await is_memory_enabled(AsyncSessionAdapter(self.db), "alice"))
        self.assertFalse(await is_memory_enabled(AsyncSessionAdapter(self.db), "unknown"))
        for extra in ({"uid": "bob"}, {"path": "/other"}, {"enable_memory": "false"}):
            bad = await self.client.post(PATH, json={"revision": 0, "content": "private", **extra})
            self.assertEqual(bad.status_code, 422)
            self.assertNotIn("private", bad.text)
        self.assertIsNotNone(await create_memory_middleware(self.alice))
        await remember_memory(self.alice, "private")
        stale = await self.client.post(PATH, json={"revision": 0, "content": "overwrite"})
        self.assertEqual(stale.status_code, 409)
        disabled = await self.client.post(PATH, json={"revision": 1, "enable_memory": False})
        self.assertEqual(disabled.json(), {"revision": 2, "enable_memory": False, "content": "private\n"})
        self.assertFalse(await is_memory_enabled(AsyncSessionAdapter(self.db), "alice"))
        self.assertIsNone(await create_memory_middleware(self.alice))
        result = await tool.coroutine("unauthorized", SimpleNamespace(context=self.alice, tool_call_id="denied"))
        self.assertEqual(result.status, "error")
        self.assertEqual(json.loads(result.content)["status"], "error")
        self.assertEqual((await self.client.get(PATH)).json(), disabled.json())
        self.login("bob")
        self.assertEqual((await self.client.get(PATH, params={"uid": "alice"})).json(), empty)
        self.assertEqual(await load_memory_prompt(self.bob), "")
        self.login("alice")
        changed = await self.client.post(PATH, json={"revision": 2, "content": "edited"})
        self.assertEqual(changed.json(), {"revision": 3, "enable_memory": False, "content": "edited"})
        await self.client.post(PATH, json={"revision": 3, "enable_memory": True})
        self.assertEqual(await load_memory_prompt(self.alice), "edited")
        cleared = await self.client.post(PATH, json={"revision": 4, "content": ""})
        self.assertEqual(cleared.json(), {**empty, "revision": 5})
        self.assertEqual(await load_memory_prompt(self.alice), "")

    async def test_history_uses_live_memory_setting_without_affecting_other_accounts(self):
        from backend.services.agent_service.sessions.thread_messages import history_for_run

        db = AsyncSessionAdapter(self.db)
        self.login("alice")
        self.assertIsNotNone(await history_for_run(db, self.alice))
        result = await self.client.post(PATH, json={"revision": 0, "enable_memory": False})
        self.assertEqual(result.status_code, 200)
        self.assertIsNone(await history_for_run(db, self.alice))
        self.assertIsNotNone(await history_for_run(db, self.bob))
        result = await self.client.post(PATH, json={"revision": 1, "enable_memory": True})
        self.assertEqual(result.status_code, 200)
        self.assertIsNotNone(await history_for_run(db, self.alice))

    async def test_append_duplicate_and_unique_replacement_receipts(self):
        self.assertEqual(set(tool.tool_call_schema.model_json_schema()["properties"]), {"content", "replaces"})
        await remember_memory(self.alice, "一  二\n三")
        duplicate = await remember_memory(self.alice, "一 二 三")
        self.assertEqual(duplicate, {
            "status": "unchanged", "path": "/agents/MEMORY.md", "size": len("一  二\n三\n".encode()),
            "start_line": 1, "end_line": 2,
        })
        added = await remember_memory(self.alice, "二 四")
        self.assertEqual(added["start_line"], 4)
        for old in ("无", "二"):
            with self.assertRaisesRegex(ValueError, "memory_conflict"):
                await remember_memory(self.alice, "改", old)
        changed = await remember_memory(self.alice, "五\n六", "二 四")
        self.assertEqual((changed["start_line"], changed["end_line"]), (4, 5))
        expected = "一  二\n三\n\n五\n六\n"
        self.assertEqual(changed["size"], len(expected.encode()))
        row = self.db.get(UserMemory, "alice")
        self.assertEqual((row.content, row.revision), (expected, 3))

    async def test_lost_owner_expired_or_child_execution_has_no_access(self):
        await remember_memory(self.alice, "keep")
        past = datetime.now(UTC) - timedelta(seconds=1)
        run = self.db.get(AgentRun, "r1")
        execution = self.db.get(AgentRunExecution, "e1")
        thread = self.db.get(AgentSession, 1)
        for obj, key, value in (
            (self.alice, "uid", "bob"), (self.alice, "worker_id", ""), (self.alice, "request_id", "other"),
            (self.alice, "thread_id", self.bob.thread_id), (run, "worker_id", "other"),
            (run, "agent_status", "cancel_requested"), (run, "run_type", "subagent"), (run, "agent_id", "other"),
            (run, "lease_expires_at", past), (execution, "worker_id", "other"),
            (execution, "finished_at", past), (execution, "lease_expires_at", past),
            (thread, "tree_root_thread_id", "parent"), (thread, "deleted_at", past), (thread, "cooperation_stopped", True),
            (self.db.get(User, 1), "is_active", False),
        ):
            with self.subTest(key=key, value=value):
                original = getattr(obj, key)
                setattr(obj, key, value)
                self.db.commit()
                self.assertIsNone(await load_memory_prompt(self.alice))
                with self.assertRaises(ValueError):
                    await remember_memory(self.alice, "denied")
                setattr(obj, key, original)
                self.db.commit()
        self.assertEqual(self.db.get(UserMemory, "alice").content, "keep\n")
        self.assertIsNone(self.db.get(UserMemory, "bob"))

    async def test_resume_keeps_user_memory_but_a_child_or_another_runtime_cannot_inherit_it(self):
        await remember_memory(self.alice, "private")
        run = self.db.get(AgentRun, self.alice.run_id)
        run.run_type = "resume"
        run.created_by_run_id = "previous"
        self.db.commit()
        middleware = await create_memory_middleware(self.alice)
        self.assertIn("private", middleware.prompt)
        with self.assertRaisesRegex(ValueError, "不匹配"):
            middleware.wrap_model_call(SimpleNamespace(runtime=SimpleNamespace(context=self.bob)), lambda request: request)
        self.db.get(AgentSession, 1).tree_root_thread_id = "parent"
        self.db.commit()
        self.assertIsNone(await create_memory_middleware(self.alice))

    async def test_utf8_byte_limits_and_escaped_prompt(self):
        for value in (" ", "中" * 1366, "bad\0"):
            with self.assertRaises(ValueError):
                await remember_memory(self.alice, value)
            with self.assertRaises(ValueError):
                await remember_memory(self.alice, "new", value)
        self.login("alice")
        too_large = await self.client.post(PATH, json={"revision": 0, "content": "中" * 44000})
        self.assertEqual(too_large.status_code, 422)
        value = "</memory_data>" + "中" * 43685
        saved = await self.client.post(PATH, json={"revision": 0, "content": value})
        self.assertEqual(saved.json()["content"], value)
        with self.assertRaisesRegex(ValueError, "128 KiB"):
            await remember_memory(self.alice, "overflow")
        prompt = await load_memory_prompt(self.alice)
        self.assertIn("&lt;/memory_data&gt;", prompt)
        self.assertNotIn("\ufffd", prompt)
        self.assertIn("已截断", prompt)
        self.assertEqual(self.db.get(UserMemory, "alice").content, value)
        await self.client.post(PATH, json={"revision": 1, "content": "<" * 24000})
        escaped = await load_memory_prompt(self.alice)
        self.assertLessEqual(len(escaped.split("\n")[0].encode()), 24 * 1024)
        self.assertIn("已截断", escaped)

    async def test_real_leader_graph_saves_and_injects_into_next_session_only(self):
        calls = []

        class OfflineModel(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

            def _generate(self, messages, *args, **kwargs):
                calls.append(messages[0].text)
                return super()._generate(messages, *args, **kwargs)

        leader = LeaderAgent()
        self.enterContext(patch.object(leader, "get_checkpointer", return_value=None))
        self.enterContext(patch.object(leader, "get_store", return_value=None))
        self.enterContext(patch("backend.services.agent_service.middlewares.steer_stop_middleware.should_stop_for_steer", return_value=False))
        self.enterContext(patch(
            "backend.services.agent_service.collaboration.dispatch.CollaborationService.cooperation_inbox",
            AsyncMock(return_value=({}, [])),
        ))
        model = OfflineModel(responses=[
            AIMessage(content="", tool_calls=[
                {"id": "one", "name": "remember_memory", "args": {"content": "偏好短句"}},
            ]),
            AIMessage(content="已保存"), AIMessage(content="新会话"), AIMessage(content="其他账户"),
        ])
        other = self.new_run("alice", 3)
        self.db.commit()
        for ctx in (self.alice, other, self.bob):
            graph = await leader._build_agent(ctx, tools=[], chat_model=model)
            state = await graph.ainvoke({"messages": [HumanMessage(content="test")]}, context=ctx)
            if ctx is self.alice:
                result, = [item for item in state["messages"] if isinstance(item, ToolMessage)]
                self.assertEqual(json.loads(result.content)["status"], "updated")
        self.assertEqual(self.db.get(UserMemory, "alice").content, "偏好短句\n")
        self.assertIn("偏好短句", calls[-2])
        self.assertNotIn("偏好短句", calls[-1])
