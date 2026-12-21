"""真实 SQLite、FastAPI、Deep Agents 文件工具与模型提示的离线验收。"""

import asyncio
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.agents.backends.composite_backend import create_composite_backend
from backend.agents.base_context import BaseContext
from backend.agents.buildin.subagents import SubAgentContext, SubAgentGraph
from backend.agents.services.agent_service import get_agent_context
from backend.api.router.skill_router import router
from backend.configs import config
from backend.database import get_db
from backend.database.models import Agent, Skill, SkillAgent, SkillInstallDraft, User
from backend.extensions.skills.middleware import SkillsMiddleware
from backend.extensions.skills.service import SkillService
from backend.utils.auth import get_current_user
from test.support.schema import create_test_tables
from test.support.workspace import bind_context

DOC = "---\nname: data-check\ndescription: Inspect columns\nmetadata:\n  version: '1.0'\n---\nRead the table.\n"


def archive(files):
    result = BytesIO()
    with zipfile.ZipFile(result, "w") as z:
        for path, content in files.items():
            z.writestr(path, content)
    return result.getvalue()


class Db:
    def __init__(self, session):
        self.session = session
        self.add = session.add
        self.get_bind = session.get_bind

    async def execute(self, statement):
        return self.session.execute(statement)

    async def flush(self):
        self.session.flush()

    async def refresh(self, obj, fields):
        self.session.refresh(obj, fields)

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()

    async def delete(self, obj):
        self.session.delete(obj)


class SkillApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(self.root)))
        self.enterContext(patch.object(config, "admin_emails", "admin@example.com"))
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            create_test_tables(conn, User, Agent, Skill, SkillAgent, SkillInstallDraft)
        self.session = self.enterContext(Session(engine, expire_on_commit=False))
        self.session.add_all([Agent(slug=a, name=a, backend_id=a) for a in ("leader", "child")])
        self.session.commit()
        self.me = SimpleNamespace(uid="alice", email="alice@example.com")
        self.other = SimpleNamespace(uid="bob", email="bob@example.com")
        self.admin = SimpleNamespace(uid="admin", email="admin@example.com")
        self.user = self.me
        self.db = Db(self.session)

        async def get_session():
            try:
                yield self.db
            finally:
                self.session.rollback()

        async def current():
            return self.user

        self.app = FastAPI()
        self.app.include_router(router)
        self.app.dependency_overrides.update({get_db: get_session, get_current_user: current})
        self.http = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                base_url="http://test/skills/",
            )
        )

    async def draft(self):
        data = archive({"demo/SKILL.md": DOC, "demo/scripts/test.py": "print(1)"})
        res = await self.http.post("import/prepare", files={"file": ("project.zip", data)})
        self.assertEqual(res.status_code, 201, res.text)
        return res.json()

    async def confirm(self, draft, shared=False, **options):
        prefix = "" if shared else "personal/"
        return await self.http.post(
            f"{prefix}install-drafts/{draft['id']}/confirm", json={"agent_slugs": ["leader"], **options}
        )

    async def view(self, agent="leader"):
        return Path(await SkillService(self.db).prepare_for_run(uid=self.user.uid, thread_id="t", agent_slug=agent))

    async def test_login_owner_expiry_admin_and_one_time_confirmation(self):
        draft = await self.draft()
        deadline = datetime.fromisoformat(draft["expires_at"])
        self.assertAlmostEqual((deadline - datetime.now(UTC)).total_seconds(), 3600, delta=5)
        self.assertEqual((await self.confirm(draft, shared=True)).status_code, 403)
        self.user = self.admin
        self.assertEqual((await self.confirm(draft, shared=True)).status_code, 404)
        self.user = self.me
        row = self.session.get(SkillInstallDraft, draft["id"])
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        self.session.commit()
        self.assertEqual((await self.confirm(draft)).status_code, 410)
        draft = await self.draft()
        self.assertEqual((await self.confirm(draft, agent_slugs=["unknown"])).status_code, 422)
        self.assertEqual((await self.confirm(draft)).status_code, 201)
        self.assertEqual((await self.confirm(draft)).status_code, 404)
        self.assertEqual((await self.confirm(await self.draft())).status_code, 409)
        del self.app.dependency_overrides[get_current_user]
        self.assertEqual((await self.http.get("http://test/skills")).status_code, 401)

    async def test_legacy_binding_validates_manifest_and_backfills_digest(self):
        legacy = Skill(uid="alice", slug="data-check", name="data-check", instruction="old instructions")
        self.session.add(legacy)
        self.session.commit()
        body = {"expected_revision": legacy.revision, "agent_slugs": ["child"]}
        self.assertEqual((await self.http.patch("data-check", json=body)).status_code, 422)
        self.assertEqual((await self.http.patch("data-check", json={**body, "content": DOC})).status_code, 200)
        legacy.content_hash = None
        self.session.commit()
        body["expected_revision"] = legacy.revision
        result = await self.http.patch("data-check", json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(len(result.json()["content_hash"]), 64)
        self.assertEqual((await self.view("child") / "data-check/SKILL.md").read_text(), DOC)

    async def test_private_files_revision_agent_scope_and_delete_reinstall(self):
        detail = (await self.confirm(await self.draft())).json()
        old = detail["revision"]
        self.assertEqual(detail["version"], "1.0")
        self.assertEqual((await self.http.get("data-check/file?path=scripts/test.py")).content, b"print(1)")
        self.assertEqual((await self.http.get("data-check/file?path=../x")).status_code, 404)
        self.assertEqual((await self.http.get("accessible?agent_slug=child")).json(), [])
        self.assertEqual(len((await self.http.get("accessible?agent_slug=leader")).json()), 1)
        root = await self.view()
        self.assertTrue((root / "data-check/SKILL.md").is_file())
        self.assertFalse((await self.view("child") / "data-check").exists())
        for user in (self.other, self.admin):
            self.user = user
            self.assertEqual((await self.http.get("http://test/skills")).json(), [])
            self.assertEqual((await self.http.get("data-check/export")).status_code, 404)
            self.assertFalse((await self.view() / "data-check").exists())
        self.user = self.me
        self.assertEqual((await self.http.patch("data-check", json={"enabled": False})).status_code, 422)
        change = await self.http.patch(
            "data-check",
            json={
                "expected_revision": old,
                "agent_slugs": ["leader", "child"],
                "content": DOC + "Second line.",
                "files": {"scripts/test.py": None, "assets/notes.txt": "note"},
            },
        )
        self.assertEqual(change.status_code, 200, change.text)
        new = change.json()["revision"]
        self.assertNotEqual(new, old)
        self.assertNotEqual(detail["content_hash"], change.json()["content_hash"])
        self.assertEqual(change.json()["files"], ["assets/notes.txt"])
        self.assertEqual(
            (await self.http.patch("data-check", json={"expected_revision": old, "enabled": False})).status_code, 409
        )
        self.assertEqual((await self.http.delete(f"data-check?expected_revision={old}")).status_code, 409)
        child = await self.view("child")
        self.assertEqual((child / "data-check/assets/notes.txt").read_text(), "note")
        self.assertEqual((await self.http.delete(f"data-check?expected_revision={new}")).status_code, 204)
        self.assertFalse((child / "data-check").exists())
        self.assertEqual((await self.confirm(await self.draft())).status_code, 201)
        self.assertEqual((await self.http.delete(f"data-check?expected_revision={old}")).status_code, 409)
        self.assertEqual((await self.view() / "data-check/SKILL.md").read_text(), DOC)

    async def test_shared_revocation_removes_live_files_and_checkpoint_metadata(self):
        self.user = self.admin
        skill = (await self.confirm(await self.draft(), shared=True, allowed_uids=["alice"])).json()
        self.user = self.other
        self.assertEqual((await self.http.get("accessible")).json(), [])
        self.user = self.me
        self.assertIsNone((await self.http.get("data-check/content")).json()["allowed_uids"])
        payload = {"expected_revision": skill["revision"], "allowed_uids": []}
        self.assertEqual((await self.http.patch("data-check", json=payload)).status_code, 403)
        root = await self.view()
        context = BaseContext(uid="alice", thread_id="t", run_id="run", skill_root=root)
        bind_context(self, context)
        backend = create_composite_backend(context, include_memory=False)
        path = "/skill/data-check/SKILL.md"
        self.assertEqual((await backend.aread(path)).file_data["content"], DOC)
        self.assertTrue((await backend.awrite("/skill/x", "bad")).error)
        middleware = SkillsMiddleware(backend=backend, sources=[("/skill/", "Agent")])
        request = ModelRequest(
            model=object(), messages=[], state={"skills_metadata": [], "skills_load_errors": ["stale"]}
        )
        handler = AsyncMock()
        await middleware.awrap_model_call(request, handler)
        first = handler.await_args.args[0]
        self.assertIn("Inspect columns", first.system_message.text)
        self.assertNotIn("Read the table", first.system_message.text)
        self.assertNotIn("stale", first.system_message.text)
        self.user = self.admin
        result = await self.http.patch("data-check", json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["content_hash"], skill["content_hash"])
        self.assertTrue((await backend.aread(path)).error)
        await middleware.awrap_model_call(request.override(state=first.state), handler)
        self.assertNotIn("Inspect columns", handler.await_args.args[0].system_message.text)
        self.user = self.me
        self.assertEqual((await self.http.get("accessible")).json(), [])
        self.assertFalse((await self.view() / "data-check").exists())

    async def test_subagent_graph_sees_only_assigned_skills_and_reloads_on_next_turn(self):
        calls = []

        class Model(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

            def _generate(self, messages, *args, **kwargs):
                calls.append(messages[0].text)
                return super()._generate(messages, *args, **kwargs)

        installed = (await self.confirm(await self.draft(), agent_slugs=["child"])).json()
        self.assertEqual((await get_agent_context(self.db, "leader", self.me)).skills, [])
        self.assertEqual((await get_agent_context(self.db, "child", self.me)).skills, ["data-check"])
        agent = SubAgentGraph()
        store, saver = InMemoryStore(), InMemorySaver()
        model = Model(responses=[AIMessage(content="ok")])
        module = "backend.agents.buildin.subagents.subagent_graph"
        with (
            patch(f"{module}.get_mcp_tools", AsyncMock(return_value=[])),
            patch(f"{module}.load_chat_model", AsyncMock(return_value=model)),
            patch.object(agent, "get_checkpointer", return_value=saver),
            patch.object(agent, "get_store", return_value=store),
        ):
            for turn in ("first", "second"):
                context = SubAgentContext(
                    uid="alice",
                    thread_id="t",
                    run_id=turn,
                    skill_root=await self.view("child"),
                    system_prompt="Review.",
                )
                bind_context(self, context)
                graph = await agent.get_agent(context)
                await graph.ainvoke(
                    {"messages": [HumanMessage(content="query")]}, {"configurable": {"thread_id": "t"}}, context=context
                )
                if turn == "first":
                    result = await self.http.patch(
                        "data-check", json={"expected_revision": installed["revision"], "enabled": False}
                    )
                    self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("Inspect columns", calls[0])
        self.assertNotIn("Inspect columns", calls[1])

    async def test_concurrent_refresh_disabled_and_static_builtin(self):
        source = self.root / "skills" / "static"
        source.mkdir(parents=True)
        (source / "SKILL.md").write_text(DOC.replace("data-check", "static"))
        skill = (await self.confirm(await self.draft())).json()
        views = await asyncio.gather(*(self.view() for _ in range(5)))
        self.assertEqual(len(set(views)), 1)
        root = views[0]
        self.assertEqual({p.name for p in root.iterdir()}, {"static", "data-check"})
        res = await self.http.patch("data-check", json={"enabled": False, "expected_revision": skill["revision"]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual([p.name for p in root.iterdir()], ["static"])
        self.assertEqual(len((await self.http.get("http://test/skills")).json()), 1)
        self.assertEqual((await self.http.get("accessible")).json(), [])
        self.assertFalse(self.session.scalar(select(Skill)).enabled)
