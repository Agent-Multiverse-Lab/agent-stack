"""真实内存数据库、工具调用和 FastAPI 审核，完全离线。"""

import tempfile
import unittest
import zipfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from langchain.tools import ToolRuntime
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.extensions.skills import router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import (
    Agent,
    AgentRun,
    AgentRunExecution,
    AgentSession,
    Skill,
    SkillInstallDraft,
    SkillToolReceipt,
    User,
)
from backend.services.agent_service.base_context import BaseContext, validate_agent_config
from backend.services.agent_service.buildin.leader import LeaderAgent
from backend.services.agent_service.buildin.subagents import SubAgentGraph
from backend.services.extension_service.tools.builtin.skill_tools import install_skill, mark_for_improvement
from backend.services.extension_service.tools.service import list_tools
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter

DOC = "---\nname: check-doc\ndescription: Review a document\n---\nCheck the references.\n"


class Db(AsyncSessionAdapter):
    async def delete(self, value):
        self.session.delete(value)


class SkillToolsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(self.root)))
        self.workspace = self.root / "workspaces/alice/project"
        self.workspace.mkdir(parents=True)
        (self.workspace / "SKILL.md").write_text(DOC)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            create_test_tables(conn)
        self.session = self.enterContext(Session(engine, expire_on_commit=False))
        self.user = User(uid="alice", email="a@example.com", password_hash="unused")
        self.other = User(uid="other", email="b@example.com", password_hash="unused")
        self.agent = Agent(slug="leader", backend_id="leader", name="Leader", internal_only=False)
        self.thread = AgentSession(id=1, thread_id="thread", uid="alice", agent_id="leader", title="Test", workdir_path="project")
        self.run = AgentRun(
            id="run", uid="alice", thread_id="thread", request_id="request", agent_session_id=1,
            agent_id="leader", worker_id="w1", agent_status="running",
        )
        self.execution = AgentRunExecution(
            id="attempt", run_id="run", execution_no=1, worker_id="w1", status="running",
            lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
        self.session.add_all([self.user, self.other, self.agent, self.thread, self.run, self.execution])
        self.session.commit()
        self.context = BaseContext(uid="alice", run_id="run", thread_id="thread", request_id="request")
        self.context.worker_id = "w1"
        self.runtime = ToolRuntime(
            context=self.context, tool_call_id="call", state={}, config={}, stream_writer=lambda _: None, store=None,
        )
        self.auth = self.user

        async def database():
            try:
                yield Db(self.session)
                self.session.commit()
            finally:
                self.session.rollback()

        self.enterContext(patch("backend.services.extension_service.tools.builtin.skill_tools.session_context", asynccontextmanager(database)))

        async def actor():
            return self.auth

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides.update({get_db: database, get_current_user: actor})
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/skills/tools/receipts/",
        ))

    def count(self, model):
        return self.session.scalar(select(func.count()).select_from(model))

    async def install(self, source="/workspace/SKILL.md", **kwargs):
        return await install_skill.ainvoke({"source": source, "runtime": self.runtime, **kwargs})

    async def improve(self, reason="  Incorrect unit conversion  "):
        return await mark_for_improvement.ainvoke({"reason": reason, "runtime": self.runtime})

    async def test_both_graphs_have_tools_and_no_identity_in_model_schema(self):
        catalog = {tool.slug: {arg.name for arg in tool.args} for tool in list_tools()}
        self.assertEqual(catalog["install_skill"], {"source", "skill_names"})
        self.assertEqual(catalog["mark_for_improvement"], {"reason"})
        for graph in (LeaderAgent, SubAgentGraph):
            self.assertTrue({"install_skill", "mark_for_improvement"} <= {tool.name for tool in graph.builtin_tools})
        with self.assertRaises(ValueError):
            validate_agent_config({"worker_id": "forged"})
        self.context.update_context({"worker_id": "forged"})
        self.assertEqual(self.context.worker_id, "w1")

    async def test_private_install_requires_review_owner_and_preserves_bytes(self):
        result = await self.install()
        self.assertEqual(result["status"], "awaiting_user_confirmation")
        self.assertEqual(self.count(Skill), 0)
        self.assertEqual(self.count(SkillInstallDraft), 1)
        (self.workspace / "SKILL.md").unlink()
        self.assertEqual(result, await self.install())
        receipt = result["id"]
        self.auth = self.other
        self.assertEqual((await self.http.get(receipt)).status_code, 404)
        self.assertEqual((await self.http.post(receipt + "/confirm")).status_code, 404)
        self.auth = self.user
        review = await self.http.get(receipt)
        self.assertEqual(review.json()["content"], DOC)
        self.assertNotIn("draft_id", review.json())
        self.assertEqual(review.headers["cache-control"], "no-store")
        for _ in range(2):
            response = await self.http.post(receipt + "/confirm", json={"shared": True, "agent_slugs": ["other"]})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "confirmed")
        self.assertEqual(self.count(Skill), 1)
        self.assertEqual(self.count(SkillInstallDraft), 0)
        detail = await self.http.get("http://test/skills/check-doc/content")
        self.assertEqual(detail.status_code, 200, detail.text)
        data = detail.json()
        self.assertEqual(data["visibility"], "private")
        self.assertEqual(data["agent_slugs"], ["leader"])
        self.assertEqual(data["content"], DOC)

    async def test_zip_preview_expiry_and_duplicate_conflict(self):
        with zipfile.ZipFile(self.workspace / "skill.zip", "w") as archive:
            archive.writestr("folder/SKILL.md", DOC)
            archive.writestr("folder/notes.txt", "review")
        proposal = await self.install("/workspace/skill.zip", skill_names=["check-doc"])
        review = (await self.http.get(proposal["id"])).json()
        self.assertEqual(review["files"], ["notes.txt"])
        self.assertEqual((await self.http.post(proposal["id"] + "/confirm")).status_code, 200)
        self.runtime.tool_call_id = "duplicate"
        other = (await self.install())["id"]
        self.assertEqual((await self.http.post(other + "/confirm")).status_code, 409)
        self.assertEqual((await self.http.get(other)).json()["status"], "pending")
        draft = self.session.scalar(select(SkillInstallDraft))
        draft.expires_at = datetime.now(UTC) - timedelta(seconds=5)
        self.session.commit()
        self.assertEqual((await self.http.get(other)).status_code, 410)
        self.assertEqual((await self.http.post(other + "/confirm")).status_code, 410)
        self.assertEqual(self.count(Skill), 1)

    async def test_workspace_and_manifest_scope(self):
        outside = self.workspace.parent / "outside.md"
        outside.write_text(DOC)
        (self.workspace / "link.md").symlink_to(outside)
        for source in ("https://example.org/a.zip", "/workspace/link.md", "/workspace/../outside.md", "/workspace/outside.md"):
            self.assertIn("错误：", await self.install(source))
        self.assertIn("错误：", await self.install(skill_names=["other"]))
        self.assertEqual(self.count(SkillInstallDraft), 0)
        self.assertEqual(self.count(SkillToolReceipt), 0)

    async def test_improvement_tracks_valid_context_and_replay_without_duplicates(self):
        for reason in ("   ", "x" * 4001):
            self.assertIn("错误：", await self.improve(reason))
        result = await self.improve()
        self.assertEqual(result, await self.improve())
        self.assertTrue(result["saved"])
        self.assertEqual(result["run_id"], "run")
        self.assertIn("错误：", await self.improve("changed"))
        self.assertIn("错误：", await self.install())
        self.assertEqual(self.count(SkillToolReceipt), 1)
        self.assertEqual((await self.http.get(result["id"])).json()["reason"], "Incorrect unit conversion")
        self.assertEqual((await self.http.post(result["id"] + "/confirm")).status_code, 422)
        self.auth = self.other
        self.assertEqual((await self.http.get(result["id"])).status_code, 404)

    async def test_revoked_and_stale_executions_cannot_write(self):
        for obj, key, value in (
            (self.context, "run_id", ""), (self.runtime, "tool_call_id", ""),
            (self.context, "uid", "other"), (self.context, "request_id", "wrong"),
            (self.context, "thread_id", "wrong"), (self.context, "worker_id", "stale"),
            (self.thread, "deleted_at", datetime.now(UTC)), (self.agent, "enabled", False),
            (self.user, "is_active", False), (self.run, "agent_status", "cancel_requested"),
            (self.execution, "lease_expires_at", datetime.now(UTC) - timedelta(minutes=1)),
            (self.execution, "finished_at", datetime.now(UTC)),
        ):
            with self.subTest(key=key):
                original = getattr(obj, key)
                setattr(obj, key, value)
                self.session.commit()
                self.assertIn("错误：", await self.improve())
                self.assertIn("错误：", await self.install())
                setattr(obj, key, original)
                self.session.commit()
        self.assertEqual(self.count(SkillToolReceipt), 0)
        self.assertEqual(self.count(SkillInstallDraft), 0)
