"""在内存 SQLite 执行真实历史查询，隔离用户记忆设置与 Worker 连接。"""

import json
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain.tools import ToolRuntime
from langchain_core.tools import ToolException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import AgentRun, AgentRunExecution, AgentSession, AgentSessionRelation, Attachment, Message, MessageAttachment
from backend.services.agent_service.buildin.leader.agent import LeaderAgent
from backend.services.agent_service.buildin.leader.context import LeaderAgentContext
from backend.services.agent_service.repositories.agent_session_repository import AgentSessionRepository
from backend.services.agent_service.sessions.public_items import list_session_items
from backend.services.extension_service.tools.builtin import thread_messages as tools
from test.support.sqlite import AsyncSessionAdapter


class HistoryToolsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (AgentSession, AgentSessionRelation, AgentRun, AgentRunExecution, Message, Attachment, MessageAttachment):
            model.__table__.create(engine)
        self.db = self.enterContext(Session(engine))
        self.enterContext(patch.object(tools, "session_context", self.connect))
        self.enabled = AsyncMock(return_value=True)
        memory = SimpleNamespace(is_memory_enabled=self.enabled)
        self.enterContext(patch.dict("sys.modules", {"backend.services.agent_service.memory": memory}))
        self.context = LeaderAgentContext(uid="owner", thread_id="current", request_id="request", run_id="run")
        self.context.worker_id = "worker"
        self.runtime = ToolRuntime(
            context=self.context, state={}, config={}, stream_writer=lambda _: None, tool_call_id="call", store=None,
        )
        now = datetime.now(UTC)
        for key, thread in enumerate(("current", "past", "foreign", "deleted", "child", "orphan", "empty"), 1):
            self.db.add(AgentSession(
                id=key, uid="other" if thread == "foreign" else "owner",
                thread_id=thread, title=f"Title {thread}", agent_id="lead",
                deleted_at=now if thread == "deleted" else None,
                tree_root_thread_id="current" if thread == "orphan" else None,
            ))
        self.run = AgentRun(
            id="run", thread_id="current", uid="owner", agent_session_id=1, agent_id="lead", agent_status="running",
            request_id="request", worker_id="worker", lease_expires_at=now + timedelta(minutes=5),
        )
        self.execution = AgentRunExecution(
            id="exec", run_id="run", execution_no=1, worker_id="worker", status="running",
            lease_expires_at=now + timedelta(minutes=5),
        )
        self.db.add_all([self.run, self.execution, AgentSessionRelation(
            uid="owner", parent_agent_session_id=1, child_agent_session_id=5, created_by_run_id="run",
        )])
        self.db.flush()
        self.next_audit_id = 1000

    @asynccontextmanager
    async def connect(self):
        yield AsyncSessionAdapter(self.db)

    def message(self, key, content, *, session=2, role="user", **kw):
        row = Message(id=key, agent_session_id=session, content=content, role=role, **kw)
        self.db.add(row)
        return row

    async def search(self, query, **kw):
        return await tools.search_thread_messages.coroutine(runtime=self.runtime, query=query, **kw)

    async def read(self, thread_id="past", **kw):
        return await tools.read_thread_messages.coroutine(runtime=self.runtime, thread_id=thread_id, **kw)

    async def test_only_top_level_owner_completed_text_is_searchable_and_readable(self):
        self.message(1, "status: 80%_OK", image_content="private", msg_metadata={"reasoning_content": "private"})
        self.message(2, "status: 800 OK", role="ai", message_type="multimodal", msg_metadata={"tool_calls": []})
        for i in range(3, 7):
            self.message(i, "status: private", session=i)
        for index, kw in enumerate((
            {"role": "system"}, {"role": "tool"}, {"status": "queued"}, {"status": "cancelled"},
            {"status": "rejected"}, {"status": "failed"}, {"message_type": "agent_state", "role": "ai"},
            {"message_type": "tool_audit"}, {"message_type": "model_audit", "role": "assistant"},
            {"execution_status": "running"}, {"message_type": "tool_result"},
        ), 20):
            self.message(index, "" if kw.get("message_type") == "tool_audit" else "status: private", **kw)

        self.assertEqual([item["message_id"] for item in (await self.search("STATUS"))["items"]], [2, 1])
        self.assertEqual((await self.search("  %_ok  "))["items"], [{
            "thread_id": "past", "title": "Title past", "message_id": 1, "role": "user", "content": "status: 80%_OK",
        }])
        self.assertEqual((await self.read())["messages"], [
            {"message_id": 1, "role": "user", "content": "status: 80%_OK"},
            {"message_id": 2, "role": "assistant", "content": "status: 800 OK"},
        ])
        self.assertEqual((await self.read("empty"))["messages"], [])
        for thread in ("foreign", "deleted", "child", "orphan", "missing"):
            with self.assertRaisesRegex(ToolException, "历史会话不存在或不可见"):
                await self.read(thread, include_tools=True)
        for anchor in (3, 20, 22, 28, 100):
            with self.assertRaisesRegex(ToolException, "历史消息不存在"):
                await self.read(message_id=anchor, include_tools=True)

    async def test_recent_and_anchored_windows_follow_run_order(self):
        start = datetime(2026, 1, 2, tzinfo=UTC)
        self.db.add(AgentRun(
            id="later", thread_id="past", uid="owner", agent_session_id=2, agent_id="lead",
            agent_status="completed", created_at=start + timedelta(minutes=1),
        ))
        for i in range(1, 26):
            self.message(i, f"body {i}", agent_run_id="later" if i == 1 else None, created_at=start)
        self.assertEqual(len((await self.search("body"))["items"]), 5)
        self.assertEqual(len((await self.search("body", limit=999))["items"]), 10)
        self.assertEqual(len((await self.read(limit=999))["messages"]), 20)
        for anchor, count, expected in ((None, 2, [25, 1]), (12, 3, [11, 12, 13]), (2, 3, [2, 3, 4]), (1, 0, [1])):
            result = await self.read(message_id=anchor, limit=count)
            self.assertEqual([m["message_id"] for m in result["messages"]], expected)
        for invalid in (" ", "x" * 257, "bad\0data"):
            with self.assertRaisesRegex(ToolException, "搜索词"):
                await self.search(invalid)

    def history_run(self, run_id, session=2, *, turn_id=None, parent=None, created_at=None, status="completed"):
        owner = self.db.get(AgentSession, session)
        self.db.add(AgentRun(
            id=run_id, thread_id=owner.thread_id, uid=owner.uid, agent_session_id=session, agent_id="lead",
            agent_status=status, created_at=created_at, turn_id=turn_id or f"turn-{run_id}",
            run_type="resume" if parent else "chat", created_by_run_id=parent,
        ))

    def tool_call(self, mid, name, status="completed", *, execute=True):
        source = self.db.get(Message, mid)
        sid = source.agent_session_id
        if not source.agent_run_id:
            source.agent_run_id = f"run-{mid}"
            self.history_run(source.agent_run_id, sid, created_at=source.created_at)
        declarations = source.msg_metadata.get("tool_calls", [])
        operation = f"private-{len(declarations)}"
        source.msg_metadata = {"tool_calls": [*declarations, {"id": operation, "name": name, "args": {"query": "private SQL"}}]}
        if not execute:
            return
        self.next_audit_id += 1
        return self.message(
            self.next_audit_id, "", role="tool", message_type="tool_audit", session=sid,
            agent_run_id=source.agent_run_id, operation_id=operation, execution_status=status,
            msg_metadata={
                "source_model_message_id": mid, "tool_name": name,
                "input": {"input": "private OCR"}, "output": "private result", "error_message": "private error",
            },
        )

    async def test_public_history_projects_each_audit_once_across_pages(self):
        start = datetime(2026, 1, 2, tzinfo=UTC)
        for mid, output in ((1, {"content": "第一轮", "artifact": [1]}), (2, "第二轮")):
            self.message(mid, "model", role="assistant", created_at=start + timedelta(minutes=mid))
            audit = self.tool_call(mid, "calculator")
            audit.msg_metadata = {"tool_name": "calculator", "output": output}
        self.message(
            3, "", role="tool", message_type="tool_audit", execution_status="completed", created_at=start,
            msg_metadata={"tool_name": None, "output": "旧记录"},
        )
        db = AsyncSessionAdapter(self.db)
        session = self.db.get(AgentSession, 2)
        with patch("backend.services.agent_service.sessions.public_items.get_storage"):
            page = await list_session_items(db, session, message_limit=2)
            previous = await list_session_items(
                db, session, message_limit=3, before_message_id=page["next_before_message_id"],
            )
        rows = previous["messages"] + page["messages"]
        self.assertEqual([row["content"] for row in rows], ["旧记录", "model", "第一轮", "model", "第二轮"])
        self.assertEqual([len(row["tool_calls"]) for row in rows], [0, 0, 1, 0, 1])
        calls = [call for row in rows for call in row["tool_calls"]]
        self.assertEqual([call["tool_call_id"] for call in calls], ["private-0", "private-0"])
        self.assertEqual([call["output"] for call in calls], [{"content": "第一轮", "artifact": [1]}, "第二轮"])

    async def test_only_explicit_bound_tools_are_projected(self):
        start = datetime(2026, 1, 2, tzinfo=UTC)
        self.message(1, "private preamble", role="assistant", created_at=start)
        self.message(2, "ok", role="assistant", created_at=start + timedelta(minutes=1))
        self.message(3, "foreign", role="assistant", session=3)
        self.tool_call(1, "calculator")
        self.tool_call(1, "web_search", "private")
        self.tool_call(3, "web_fetch")
        self.assertEqual((await self.search("private"))["items"], [])
        self.assertEqual((await self.read())["tool_calls"], [])
        self.assertEqual(len((await self.read())["messages"]), 1)
        self.assertEqual((await self.read(limit=1, include_tools=True))["tool_calls"], [])
        result = await self.read(message_id=1, include_tools=True)
        self.assertEqual([item["message_id"] for item in result["messages"]], [1, 2])
        self.assertEqual(result["tool_calls"], [
            {"name": "calculator", "status": "success"}, {"name": "web_search", "status": "unknown"},
        ])
        self.assertNotIn("private", str(result))

    async def test_reused_id_is_bound_to_source_session_and_turn_across_resume(self):
        for mid, session in ((1, 2), (2, 2), (3, 3)):
            self.message(mid, "private preamble", role="assistant", session=session)
        self.tool_call(1, "calculator")
        audit = self.tool_call(2, "web_search", status="failed")
        self.db.get(AgentRun, "run-2").agent_status = "interrupted"
        self.history_run("resume", turn_id="turn-run-2", parent="run-2", status="interrupted")
        self.history_run("resume-again", turn_id="turn-run-2", parent="resume")
        audit.agent_run_id = "resume-again"
        self.tool_call(3, "web_fetch")
        for anchor, name, status in ((1, "calculator", "success"), (2, "web_search", "error")):
            result = await self.read(message_id=anchor, limit=1, include_tools=True)
            self.assertEqual(result["messages"], [{"message_id": anchor, "role": "assistant", "content": ""}])
            self.assertEqual(result["tool_calls"], [{"name": name, "status": status}])
            self.assertNotIn("private", str(result))

    async def test_unbound_foreign_or_mismatching_audits_do_not_make_a_declaration_visible(self):
        for mid in range(1, 12):
            self.message(mid, "private", role="assistant")
        # 两条来源均复用 private-0，但一条没有审计，另一条没有来源指针。
        self.tool_call(1, "calculator", execute=False)
        self.tool_call(2, "calculator").msg_metadata = {"tool_name": "calculator"}

        wrong_turn = self.tool_call(3, "calculator")
        self.db.get(AgentRun, "run-3").agent_status = "interrupted"
        self.history_run("another-turn", turn_id="wrong", parent="run-3")
        wrong_turn.agent_run_id = "another-turn"

        foreign = self.tool_call(4, "calculator")
        self.db.get(AgentRun, "run-4").agent_status = "interrupted"
        self.history_run("another-owner", 3, turn_id="turn-run-4", parent="run-4")
        foreign.agent_session_id, foreign.agent_run_id = 3, "another-owner"

        self.tool_call(5, "calculator").operation_id = "other-call"
        self.tool_call(6, "calculator").msg_metadata = {"tool_name": "web_search", "source_model_message_id": 6}
        self.tool_call(7, "calculator")
        self.tool_call(7, "mysql_query", execute=False)

        for mid, bad_id in ((8, "8"), (9, "malformed"), (10, 999999999999999999999999)):
            self.tool_call(mid, "calculator").msg_metadata = {"tool_name": "calculator", "source_model_message_id": bad_id}

        unrelated = self.tool_call(11, "calculator")
        self.db.get(AgentRun, "run-11").agent_status = "interrupted"
        self.history_run("sibling", turn_id="turn-run-11", parent="run-3")
        unrelated.agent_run_id = "sibling"

        for mid, malformed in enumerate((None, "private", {}, ["private"], [None]), 12):
            self.message(mid, "private", role="assistant", msg_metadata={"tool_calls": malformed})

        self.assertEqual((await self.search("private"))["items"], [])
        result = await self.read(include_tools=True)
        self.assertEqual(result["messages"], [])
        self.assertEqual(result["tool_calls"], [])
        with self.assertRaisesRegex(ToolException, "历史消息不存在"):
            await self.read(message_id=7, include_tools=True)

    async def test_private_and_mixed_calls_cannot_be_located_by_text_count_or_anchor(self):
        names = (
            "mysql_query", "mysql_list_tables", "mysql_describe_table", "mcp_personal_lookup", "ocr_parse_file",
            "mark_for_improvement", "remember_memory", "read_thread_messages", "search_thread_messages", "new_tool",
        )
        for mid, name in enumerate(names, 1):
            self.message(mid, f"private SQL {name}", role="ai")
            self.tool_call(mid, name)
        self.tool_call(1, "calculator")
        self.message(11, "", role="tool", message_type="tool_audit", msg_metadata={"output": "private SQL audit"})
        self.message(12, "SQL 语法", role="user")
        self.message(13, "SQL 示例", role="assistant")
        self.assertEqual((await self.search("private"))["items"], [])
        self.assertEqual([row["message_id"] for row in (await self.search("SQL"))["items"]], [13, 12])
        for include in (False, True):
            result = await self.read(include_tools=include)
            self.assertEqual([item["message_id"] for item in result["messages"]], [12, 13])
            self.assertEqual(result["tool_calls"], [])
            self.assertNotIn("private", str(result))
        for mid in range(1, 12):
            with self.assertRaisesRegex(ToolException, "历史消息不存在"):
                await self.read(message_id=mid, include_tools=True)

    async def test_history_tools_are_bound_to_the_leader_only_when_enabled(self):
        leader = LeaderAgent()
        module = "backend.services.agent_service.buildin.leader.agent"
        with (
            patch(f"{module}.get_mcp_tools", AsyncMock(return_value=[])),
            patch(f"{module}.load_chat_model", AsyncMock()),
            patch.object(leader, "_build_agent", AsyncMock()) as build,
        ):
            for enabled in (True, False):
                self.enabled.return_value = enabled
                await leader.get_agent(self.context)
                names = {tool.name for tool in build.await_args.kwargs["tools"]}
                self.assertEqual("search_thread_messages" in names, enabled)
                self.assertEqual("read_thread_messages" in names, enabled)

    async def test_history_root_filter_preserves_cooperation_tree_queries(self):
        self.db.get(AgentSession, 5).tree_root_thread_id = "current"
        tree = self.db.scalars(AgentSessionRepository.accessible_sessions("owner", root_thread_id="current"))
        self.assertEqual({row.thread_id for row in tree}, {"current", "child"})
        with self.assertRaisesRegex(ToolException, "不可见"):
            await self.read("child")

    async def test_tool_schema_live_gate_and_error_receipt(self):
        search, read = await tools.thread_message_tools(self.context)
        self.assertEqual(set(search.tool_call_schema.model_json_schema()["properties"]), {"query", "limit"})
        self.assertEqual(set(read.tool_call_schema.model_json_schema()["properties"]), {"thread_id", "message_id", "include_tools", "limit"})
        self.message(1, "Visible")
        args = {"type": "tool_call", "id": "call", "name": read.name, "args": {"runtime": self.runtime, "thread_id": "past"}}
        receipt = await read.ainvoke(args)
        self.assertEqual(receipt.status, "success")
        self.assertEqual(json.loads(receipt.content)["messages"][0]["content"], "Visible")
        self.assertEqual(self.enabled.await_args.args[1], "owner")
        self.enabled.return_value = False
        self.assertEqual(await tools.thread_message_tools(self.context), [])
        denied = await read.ainvoke(args)
        self.assertEqual(denied.status, "error")
        self.assertNotIn("Visible", denied.content)
        with self.assertRaisesRegex(ToolException, "无权查询"):
            await self.search("Visible")

    async def test_stale_worker_wrong_caller_and_child_cannot_query(self):
        for field, value in (
            ("worker_id", ""), ("worker_id", "other"), ("uid", "other"), ("request_id", "forged"),
            ("run_id", "missing"), ("thread_id", "past"),
        ):
            with patch.object(self.context, field, value), self.assertRaisesRegex(ToolException, "无权查询"):
                await self.read()
        with patch.object(self.run, "agent_id", "another"), self.assertRaisesRegex(ToolException, "无权查询"):
            await self.read()
        self.run.agent_session_id, self.run.thread_id = 5, "child"
        with patch.object(self.context, "thread_id", "child"), self.assertRaisesRegex(ToolException, "无权查询"):
            await self.search("x")
        self.run.agent_session_id, self.run.thread_id = 1, "current"
        self.execution.lease_expires_at = datetime.now(UTC) - timedelta(minutes=1)
        self.assertEqual(await tools.thread_message_tools(self.context), [])
        with self.assertRaisesRegex(ToolException, "无权查询"):
            await self.read()

    async def test_utf8_and_escaped_json_budgets_keep_anchor(self):
        for i in range(1, 21):
            self.message(i, "文" * 1000 + "needle" + "\x01" * 10000, role="assistant")
        preview = await self.search("needle", limit=10)
        self.assertLessEqual(len(json.dumps(preview, ensure_ascii=False).encode()), 16384)
        self.assertIn("needle", preview["items"][0]["content"])
        self.assertLessEqual(len(preview["items"][0]["content"].encode()), 512)
        result = await self.read(message_id=10)
        self.assertTrue(result["truncated"])
        self.assertIn(10, [m["message_id"] for m in result["messages"]])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), 65536)
        self.assertLessEqual(sum(len(m["content"].encode()) for m in result["messages"]), 32768)
        self.assertTrue(all(len(m["content"].encode()) <= 8192 for m in result["messages"]))
        for _ in range(12):
            self.tool_call(10, "calculator", "private")
        result = await self.read(message_id=10, limit=1, include_tools=True)
        self.assertEqual(result["tool_calls"], [{"name": "calculator", "status": "unknown"}] * 10)
        self.assertTrue(result["truncated"])
