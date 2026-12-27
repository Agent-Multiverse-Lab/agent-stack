"""真实 SQLite 权限查询和模拟对象存储，不连接模型、向量库或外部服务。"""

import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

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
from backend.services.extension_service.tools.builtin import knowledge as tools
from backend.services.knowledge_service import operations as knowledge_service


class AgentKnowledgeToolsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (User, AgentSession, AgentRun, AgentSessionRelation, KnowledgeBase, KnowledgeFile, Department, KnowledgeIdentity):
            model.__table__.create(engine)
        self.db = self.enterContext(Session(engine))
        self.owner = User(uid="owner", email="user@test", password_hash="unused")
        self.base = KnowledgeBase(kb_id="kb", uid="owner", name="Finance", settings={"_connection": "secret"})
        self.parent = AgentSession(
            id=1, uid="owner", thread_id="main", agent_id="lead", title="Main",
            agent_session_metadata={"knowledge_base_ids": ["kb", "foreign", "paused"]},
        )
        self.child = AgentSession(
            id=2, uid="owner", thread_id="child", agent_id="search", title="Child",
            agent_session_metadata={"knowledge_base_ids": ["other"]},
        )
        self.run = AgentRun(
            id="run", uid="owner", thread_id="child", agent_session_id=2, agent_id="search",
            agent_status="running", run_type="subagent", created_by_run_id="lead",
        )
        self.relation = AgentSessionRelation(
            uid="owner", parent_agent_session_id=1, child_agent_session_id=2, created_by_run_id="lead",
        )
        self.db.add_all([
            self.owner, self.base, self.parent, self.child, self.run, self.relation,
            User(uid="outsider", email="other@test", password_hash="unused"),
            AgentRun(id="lead", uid="owner", thread_id="main", agent_session_id=1, agent_id="lead", agent_status="running"),
            KnowledgeBase(kb_id="foreign", uid="outsider", name="Foreign"),
            KnowledgeBase(kb_id="other", uid="owner", name="Other"),
            KnowledgeBase(kb_id="paused", uid="owner", name="Paused", status="inactive"),
        ])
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
        self.db.flush()
        self.runtime = SimpleNamespace(context=SimpleNamespace(uid="owner", thread_id="child", run_id="run"))
        self.download = AsyncMock(return_value=b"Title\r\nValue [A]+\r\nMore\r\nAnother [a]+")
        storage = SimpleNamespace(adownload_file=self.download)
        self.enterContext(patch.object(knowledge_service, "get_storage", return_value=storage))
        self.enterContext(patch.object(tools, "get_session_maker", return_value=self.session))

    @asynccontextmanager
    async def session(self):
        async def execute(statement):
            return self.db.execute(statement)

        yield SimpleNamespace(execute=execute)

    async def call(self, tool, **params):
        return await tool.coroutine(runtime=self.runtime, **params)

    async def test_list_find_open_only_expose_public_fields_and_paginate(self):
        self.assertEqual(await self.call(tools.list_kbs), {
            "knowledge_bases": [{"kb_id": "kb", "name": "Finance"}], "has_more": False,
        })
        files = await self.call(tools.search_file, kb_id="kb", query="rates", limit=1)
        self.assertTrue(files["has_more"])
        self.assertEqual(files["files"], [{"file_id": "b", "file_name": "Rates.txt"}])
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
        self.download.assert_called_with("knowledgebases", "private/md/a", max_bytes=4 * 1024 * 1024)

    async def test_unselected_foreign_unpublished_and_staging_generation_are_rejected(self):
        for kb_id, file_id in [("foreign", "foreign"), ("other", "other"), ("kb", "foreign"), ("kb", "draft")]:
            self.assertIn("error", await self.call(tools.open_kb_document, kb_id=kb_id, file_id=file_id))
        for kb_id in ("other", "foreign", "paused"):
            self.assertIn("error", await self.call(tools.search_file, kb_id=kb_id))
        self.db.get(KnowledgeFile, "a").processing_params = {"_chunks": "staging"}
        self.assertIn("error", await self.call(tools.find_kb_document, kb_id="kb", file_id="a", query="value"))
        self.assertEqual((await self.call(tools.search_file, kb_id="kb"))["files"], [{"file_id": "b", "file_name": "Rates.txt"}])
        self.download.assert_not_called()

    async def test_revoked_owner_role_hides_managed_base_from_existing_root_and_child(self):
        identity = KnowledgeIdentity(uid="owner", role="admin")
        self.db.add(identity)
        self.base.settings = {"_managed": True}
        self.assertTrue((await self.call(tools.list_kbs))["knowledge_bases"])
        identity.role = "user"
        for thread_id, run_id in [("child", "run"), ("main", "lead")]:
            self.runtime.context.thread_id, self.runtime.context.run_id = thread_id, run_id
            self.assertEqual((await self.call(tools.list_kbs))["knowledge_bases"], [])
            self.assertIn("error", await self.call(tools.knowledge_search, kb_id="kb", query="hello"))
            self.assertIn("error", await self.call(tools.search_file, kb_id="kb"))
            self.assertIn("error", await self.call(tools.open_kb_document, kb_id="kb", file_id="a"))
        self.download.assert_not_called()

    async def test_disabled_department_revokes_existing_agent_selection(self):
        department = Department(id=2, name="研发")
        self.db.add(department)
        self.db.add(KnowledgeIdentity(uid="owner", department_id=2, is_department_admin=True))
        self.base.settings = {"_managed": True}
        self.assertTrue((await self.call(tools.list_kbs))["knowledge_bases"])
        department.is_active = False
        self.assertEqual((await self.call(tools.list_kbs))["knowledge_bases"], [])
        self.assertIn("error", await self.call(tools.open_kb_document, kb_id="kb", file_id="a"))
        self.download.assert_not_called()
        department.is_active = True
        self.assertTrue((await self.call(tools.list_kbs))["knowledge_bases"])

    async def test_each_call_rechecks_identity_run_relation_and_parent_selection(self):
        for target, key, value in [
            (self.runtime.context, "uid", "outsider"), (self.runtime.context, "thread_id", "main"),
            (self.run, "agent_status", "completed"), (self.owner, "is_active", False),
            (self.parent, "agent_session_metadata", {}), (self.relation, "deleted_at", datetime.now(UTC)),
        ]:
            old = getattr(target, key)
            setattr(target, key, value)
            self.assertEqual((await self.call(tools.list_kbs))["knowledge_bases"], [])
            self.assertIn("error", await self.call(tools.open_kb_document, kb_id="kb", file_id="a"))
            setattr(target, key, old)
        self.download.assert_not_called()

    async def test_late_content_and_storage_errors_do_not_expose_data(self):
        async def revise(*args, **kwargs):
            self.db.get(KnowledgeFile, "a").markdown_revision += 1
            return b"private late content"

        async def revoke(*args, **kwargs):
            self.parent.agent_session_metadata = {}
            return b"private late content"

        for effect in (OSError("private object key"), revise, revoke):
            self.download.side_effect = effect
            result = await self.call(tools.open_kb_document, kb_id="kb", file_id="a")
            self.assertEqual(set(result), {"error"})
            self.assertNotIn("private", str(result))

    async def test_bounded_query_and_continuation_inside_a_long_line(self):
        args = {"kb_id": "kb", "file_id": "a"}
        for params in ({"limit": 81}, {"start_column": 0}, {"start_line": -1}):
            self.assertIn("error", await self.call(tools.open_kb_document, **args, **params))
        for query in ("", "x" * 129, "a\nb"):
            self.assertIn("error", await self.call(tools.find_kb_document, **args, query=query))
        self.assertIn("error", await self.call(tools.list_kbs, limit=21))
        self.assertIn("error", await self.call(tools.search_file, kb_id="kb", offset=-1))
        self.download.assert_not_called()
        self.download.return_value = b"a" * 8000 + b"rest\nnext"
        first = await self.call(tools.open_kb_document, **args)
        self.assertTrue(first["lines"][0]["truncated"])
        self.assertEqual((first["next_line"], first["next_column"]), (1, 8001))
        page = await self.call(tools.open_kb_document, **args, start_line=1, start_column=8001)
        self.assertEqual([row["text"] for row in page["lines"]], ["rest", "next"])
