"""用 PostgreSQL、MinIO 和 LangGraph 验证子会话对已发布知识文档的访问。"""

import json
from datetime import UTC, datetime

from langchain_core.messages import AIMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from sqlalchemy import event, select
from sqlalchemy.util import await_only

from backend.infrastructure.database.models import (
    AgentRun,
    AgentSession,
    AgentSessionRelation,
    Department,
    KnowledgeBase,
    KnowledgeFile,
    KnowledgeIdentity,
    User,
)
from backend.services.agent_service.base_context import BaseContext
from backend.services.extension_service.tools.builtin import knowledge as tools
from test.integration.services.task_case import TaskCase


class AgentKnowledgeToolsTest(TaskCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db = await self.enterAsyncContext(self.sessions())
        self.owner = await self.db.scalar(select(User).where(User.uid == "owner"))
        self.base = await self.db.get(KnowledgeBase, "kb")
        self.base.settings = {"_connection": "secret"}
        self.parent = await self.db.scalar(select(AgentSession).where(AgentSession.thread_id == "thread"))
        self.parent.agent_session_metadata = {"knowledge_base_ids": ["kb", "foreign", "paused"]}
        child = AgentSession(
            uid="owner", thread_id="child", agent_id="search", title="Child",
            agent_session_metadata={"knowledge_base_ids": ["other"]},
        )
        self.db.add_all([child, User(uid="outsider", email="other@test", password_hash="unused")])
        await self.db.flush()
        self.db.add_all([
            AgentRun(id="lead", uid="owner", thread_id="thread", agent_session_id=self.parent.id,
                     agent_id="leader", agent_status="running"),
            KnowledgeBase(kb_id="foreign", uid="outsider", name="Foreign"),
            KnowledgeBase(kb_id="other", uid="owner", name="Other"),
            KnowledgeBase(kb_id="paused", uid="owner", name="Paused", status="inactive"),
        ])
        await self.db.flush()
        self.child_run = AgentRun(
            id="run", uid="owner", thread_id="child", agent_session_id=child.id, agent_id="search",
            agent_status="running", run_type="subagent", created_by_run_id="lead",
        )
        self.relation = AgentSessionRelation(
            uid="owner", parent_agent_session_id=self.parent.id, child_agent_session_id=child.id, created_by_run_id="lead",
        )
        self.db.add_all([self.child_run, self.relation])
        for file_id, kb_id, name, status in [
            ("a", "kb", "Rates_5%.txt", "indexed"), ("b", "kb", "Rates.txt", "extracted"),
            ("draft", "kb", "Draft.txt", "parsed"), ("other", "other", "Hidden.txt", "indexed"),
            ("foreign", "foreign", "Foreign.txt", "indexed"),
        ]:
            self.db.add(KnowledgeFile(
                kb_id=kb_id, file_id=file_id, original_file_name=name, original_object_name="private/" + file_id,
                markdown_object_name="private/md/" + file_id, markdown_revision=3, index_generation="current",
                processing_params={"_chunks": "current", "credentials": "secret"}, status=status,
                content_type="text/plain", file_size=32,
            ))
        await self.db.commit()
        self.context = BaseContext(uid="owner", thread_id="child", run_id="run")
        graph = StateGraph(MessagesState, context_schema=BaseContext)
        graph.add_node("tools", ToolNode([
            tools.list_kbs, tools.search_file, tools.find_kb_document, tools.open_kb_document, tools.knowledge_search,
        ], handle_tool_errors=False))
        graph.add_edge(START, "tools")
        self.graph = graph.compile()

    async def call(self, tool, **params):
        call = {"name": tool.name, "id": "read", "args": params}
        result = await self.graph.ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]}, context=self.context)
        return json.loads(result["messages"][-1].content)

    async def put_document(self, content):
        await self.storage.aupload_file(self.bucket, "private/md/a", content, "text/markdown")

    async def test_list_find_open_only_expose_public_fields_and_paginate(self):
        await self.put_document(b"Title\r\nValue [A]+\r\nMore\r\nAnother [a]+")
        self.assertEqual(await self.call(tools.list_kbs), {
            "knowledge_bases": [{"kb_id": "kb", "name": "Knowledge"}], "has_more": False,
        })
        files = await self.call(tools.search_file, kb_id="kb", query="rates", limit=1)
        self.assertTrue(files["has_more"])
        more = await self.call(tools.search_file, kb_id="kb", query="rates", offset=1, limit=1)
        self.assertFalse(more["has_more"])
        # 标点的排序依赖数据库区域设置，翻页必须覆盖全部文件且没有重复。
        self.assertCountEqual(files["files"] + more["files"], [
            {"file_id": "a", "file_name": "Rates_5%.txt"}, {"file_id": "b", "file_name": "Rates.txt"},
        ])
        literal = await self.call(tools.search_file, kb_id="kb", query="_%")
        self.assertEqual(literal["files"], [])
        match = await self.call(tools.search_file, kb_id="kb", query="5%")
        self.assertEqual(match["files"], [{"file_id": "a", "file_name": "Rates_5%.txt"}])
        args = {"kb_id": "kb", "file_id": match["files"][0]["file_id"]}
        found = await self.call(tools.find_kb_document, **args, query="[a]+", limit=1)
        self.assertEqual(found["lines"], [{"line": 2, "column": 1, "text": "Value [A]+", "truncated": False}])
        self.assertEqual(found["next_line"], 4)
        page = await self.call(tools.open_kb_document, **args, start_line=found["next_line"])
        self.assertEqual(page["lines"][0]["text"], "Another [a]+")
        self.assertFalse(page["has_more"])
        self.assertEqual((page["revision"], page["generation"]), (3, "current"))
        self.assertNotIn("secret", str(page))
        self.assertNotIn("private", str(page))

    async def test_unselected_foreign_unpublished_and_staging_generation_are_rejected(self):
        for kb_id, file_id in [("foreign", "foreign"), ("other", "other"), ("kb", "foreign"), ("kb", "draft")]:
            reply = await self.call(tools.open_kb_document, kb_id=kb_id, file_id=file_id)
            self.assertIn("不可读取", reply["error"])
        for kb_id in ("other", "foreign", "paused"):
            self.assertIn("error", await self.call(tools.search_file, kb_id=kb_id))
        (await self.db.get(KnowledgeFile, "a")).processing_params = {"_chunks": "staging"}
        await self.db.commit()
        reply = await self.call(tools.find_kb_document, kb_id="kb", file_id="a", query="value")
        self.assertIn("不可读取", reply["error"])
        self.assertEqual((await self.call(tools.search_file, kb_id="kb"))["files"], [{"file_id": "b", "file_name": "Rates.txt"}])

    async def test_managed_access_tracks_owner_role_and_department_for_existing_runs(self):
        await self.put_document(b"private")
        department = Department(name="研发")
        self.db.add(department)
        await self.db.flush()
        identity = KnowledgeIdentity(uid="owner", role="admin", department_id=department.id)
        self.db.add(identity)
        self.base.settings = {"_managed": True}
        await self.db.commit()
        self.assertTrue((await self.call(tools.list_kbs))["knowledge_bases"])

        identity.role = "user"
        await self.db.commit()
        for thread_id, run_id in [("child", "run"), ("thread", "lead")]:
            self.context.thread_id, self.context.run_id = thread_id, run_id
            self.assertEqual((await self.call(tools.list_kbs))["knowledge_bases"], [])
            self.assertIn("error", await self.call(tools.knowledge_search, kb_id="kb", query="hello"))
            self.assertIn("error", await self.call(tools.search_file, kb_id="kb"))
            self.assertIn("error", await self.call(tools.open_kb_document, kb_id="kb", file_id="a"))

        self.context.thread_id, self.context.run_id = "child", "run"
        identity.is_department_admin = True
        for active in (True, False, True):
            department.is_active = active
            await self.db.commit()
            self.assertEqual(bool((await self.call(tools.list_kbs))["knowledge_bases"]), active)
            reply = await self.call(tools.open_kb_document, kb_id="kb", file_id="a")
            self.assertEqual("lines" in reply, active)

    async def test_each_call_rechecks_identity_run_relation_and_parent_selection(self):
        await self.put_document(b"private")
        for target, key, value in [
            (self.context, "uid", "outsider"), (self.context, "thread_id", self.parent.thread_id),
            (self.child_run, "agent_status", "completed"), (self.owner, "is_active", False),
            (self.parent, "agent_session_metadata", {}), (self.relation, "deleted_at", datetime.now(UTC)),
        ]:
            old = getattr(target, key)
            setattr(target, key, value)
            await self.db.commit()
            self.assertEqual((await self.call(tools.list_kbs))["knowledge_bases"], [])
            self.assertIn("error", await self.call(tools.open_kb_document, kb_id="kb", file_id="a"))
            setattr(target, key, old)

    async def test_late_content_and_storage_errors_do_not_expose_data(self):
        args = {"kb_id": "kb", "file_id": "a"}
        for content in (None, b"x" * (4 * 1024 * 1024 + 1)):
            if content:
                await self.put_document(content)
            result = await self.call(tools.open_kb_document, **args)
            self.assertEqual(set(result), {"error"})
            self.assertNotIn("private", str(result))
            self.assertIn("4 MiB", result["error"])

        await self.put_document(b"private late content")
        document = await self.db.get(KnowledgeFile, "a")

        # 工具已读到发布修订。用另一连接提交变更，随后正常下载并重新鉴权。
        @event.listens_for(self.engine.sync_engine, "after_execute")
        def commit_change(conn, statement, multiparams, params, options, result):
            if statement.is_select and "markdown_revision" in result.keys() and self.db.dirty:
                await_only(self.db.commit())

        self.addCleanup(event.remove, self.engine.sync_engine, "after_execute", commit_change)
        for target, attr, value in [(document, "markdown_revision", 4), (self.parent, "agent_session_metadata", {})]:
            with self.subTest(change=attr):
                setattr(target, attr, value)
                result = await self.call(tools.open_kb_document, **args)
                self.assertFalse(self.db.dirty)
                self.assertEqual(result, {"error": "文档或访问范围已变化，请重新检索"})

    async def test_bounded_query_and_continuation_inside_a_long_line(self):
        args = {"kb_id": "kb", "file_id": "a"}
        for params in ({"limit": 81}, {"start_column": 0}, {"start_line": -1}):
            self.assertIn("error", await self.call(tools.open_kb_document, **args, **params))
        for query in ("", "x" * 129, "a\nb"):
            self.assertIn("error", await self.call(tools.find_kb_document, **args, query=query))
        self.assertIn("error", await self.call(tools.list_kbs, limit=21))
        self.assertIn("error", await self.call(tools.search_file, kb_id="kb", offset=-1))
        await self.put_document(b"a" * 8000 + b"rest\nnext")
        first = await self.call(tools.open_kb_document, **args)
        self.assertTrue(first["lines"][0]["truncated"])
        self.assertEqual((first["next_line"], first["next_column"]), (1, 8001))
        page = await self.call(tools.open_kb_document, **args, start_line=1, start_column=8001)
        self.assertEqual([row["text"] for row in page["lines"]], ["rest", "next"])
