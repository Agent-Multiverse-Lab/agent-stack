"""真实 SQLite、FastAPI、Deep Agents 文件工具与模型提示的离线验收。"""

import asyncio
import hashlib
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.extensions.skills import router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import Agent, Skill, SkillAgent, SkillInstallDraft, User
from backend.services.agent_service.backends.composite_backend import create_composite_backend
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.buildin.subagents import SubAgentContext, SubAgentGraph
from backend.services.agent_service.execution.input_config import skill_selection
from backend.services.agent_service.execution.runner import _build_agent_runtime
from backend.services.agent_service.management import get_agent_context
from backend.services.agent_service.middlewares.skill_middleware import SkillMiddleware
from backend.services.extension_service.skills.service import SkillService
from test.support.schema import create_test_tables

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

    async def runtime(self, agent="leader", **options):
        return await SkillService(self.db).prepare_for_run(
            uid=self.user.uid, thread_id="t", agent_slug=agent, **options
        )

    async def view(self, agent="leader"):
        return Path((await self.runtime(agent)).root)

    def test_request_accepts_only_identifiers(self):
        self.assertEqual(skill_selection({}), {})
        self.assertEqual(skill_selection({"skills": []}), {"skills": []})
        self.assertEqual(skill_selection({"skills": ["demo", "demo"]}), {"skills": ["demo"]})
        for value in ("demo", None, ["../demo"], [{"slug": "demo", "description": "spoof"}]):
            with self.assertRaises(ValueError):
                skill_selection({"preload_skills": value})

    async def test_snapshot_identifies_only_resolved_packages_and_actual_preloads(self):
        detail = (await self.confirm(await self.draft())).json()
        runtime = await self.runtime(selected=["missing", "data-check"], preload=["data-check"])
        self.assertEqual(runtime.snapshot(), [{
            "slug": "data-check", "source_scope": "personal", "version": "1.0",
            "revision": detail["revision"], "content_hash": detail["content_hash"],
            "preload_content_hash": hashlib.sha256(DOC.encode()).hexdigest(),
        }])
        self.assertEqual((await self.runtime(selected=[])).snapshot(), [])
        self.assertNotIn("preload_content_hash", (await self.runtime()).snapshot()[0])
        self.user = self.other
        self.assertEqual((await self.runtime(preload=["data-check"])).snapshot(), [])

    async def test_builtin_asset_update_invalidates_old_preload_even_with_unchanged_manifest(self):
        directory = self.root / "skills" / "static"
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(DOC.replace("data-check", "static"))
        script = directory / "check.py"
        script.write_text("print(1)")
        original = await self.runtime(preload=["static"])
        first = original.snapshot()[0]
        self.assertEqual((first["source_scope"], first["version"]), ("builtin", "1.0"))
        self.assertEqual((await self.runtime(preload=["static"])).snapshot(), [first])
        self.assertTrue(original.current())
        script.write_text("print(2)")
        latest = (await self.runtime(preload=["static"])).snapshot()[0]
        self.assertNotEqual(latest["content_hash"], first["content_hash"])
        self.assertEqual(latest["preload_content_hash"], first["preload_content_hash"])
        self.assertEqual(original.current(), ())
        self.assertEqual(original.snapshot(), [first])

    async def test_agent_selection_and_preload_use_the_authorized_manifest(self):
        directory = self.root / "skills" / "static"
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(DOC.replace("data-check", "static").replace("Read the table.", "Static body."))
        malformed = directory.parent / "broken"
        malformed.mkdir()
        (malformed / "SKILL.md").write_text("bad")
        (directory.parent / "linked").symlink_to(directory)
        await self.confirm(await self.draft())
        catalog = (await self.http.get("accessible?agent_slug=leader")).json()
        self.assertEqual([item["slug"] for item in catalog], ["static", "data-check"])
        self.assertEqual(catalog[0]["source_type"], "builtin")
        self.assertNotIn("content", catalog[0])
        self.assertEqual((await get_agent_context(self.db, "leader", self.me)).skills, ["static", "data-check"])

        leader = self.session.scalar(select(Agent).where(Agent.slug == "leader"))
        leader.backend_id = "LeaderAgent"
        leader.internal_only = False
        sessions = SimpleNamespace(
            get_agent_session_by_thread_id_for_user=AsyncMock(return_value=SimpleNamespace(agent_id="leader"))
        )
        with patch("backend.services.agent_service.execution.runner.AgentSessionRepository", return_value=sessions):
            _, _, _, context = await _build_agent_runtime(
                "leader", self.me, "t", self.db, "run", "req",
                config_snapshot={
                    "backend_id": leader.backend_id, "model_spec": "provider:model",
                    "skills": ["data-check", "static", "data-check", "unknown"], "preload_skills": ["data-check", "unknown"],
                },
            )
        request = ModelRequest(
            model=object(), messages=[], runtime=SimpleNamespace(context=context), system_message=SystemMessage("original")
        )
        handler = AsyncMock()
        await SkillMiddleware().awrap_model_call(request, handler)
        prompt = handler.await_args.args[0].system_message.text
        self.assertIn("original", prompt)
        self.assertIn("### 内置技能", prompt)
        self.assertIn("### 个人技能", prompt)
        self.assertIn("/skill/static/SKILL.md", prompt)
        self.assertNotIn("Static body.", prompt)
        self.assertEqual(prompt.count("Read the table."), 1)
        self.assertNotIn("unknown", prompt)
        self.assertNotIn(str(self.root), prompt)
        self.assertEqual(request.system_message.text, "original")
        self.assertEqual((await self.runtime(selected=[], preload=["static"])).skills, ())
        self.assertEqual((await self.runtime("child", selected=["data-check"], preload=["data-check"])).skills, ())
        self.user = self.other
        self.assertEqual((await self.runtime(selected=["data-check"], preload=["data-check"])).skills, ())

    async def test_invalid_dependencies_rejected_at_installation(self):
        for declaration in (
            "tool_dependencies: search", "mcp_dependencies: [null]", "tool_dependencies: [a, a]",
            "skill_dependencies: [../bad]", "mcp_dependencies: [' ']",
        ):
            with self.subTest(declaration=declaration):
                body = DOC.replace("metadata:", f"{declaration}\nmetadata:")
                response = await self.http.post("import/prepare", files={"file": ("SKILL.md", body)})
                self.assertEqual(response.status_code, 422)

    async def test_dependencies_need_a_live_activation_and_only_expand_authorized_skills(self):
        directory = self.root / "skills" / "summary"
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(DOC.replace("data-check", "summary").replace(
            "metadata:", "tool_dependencies: [web_search]\nskill_dependencies: [data-check]\nmetadata:",
        ))
        body = DOC.replace("metadata:", "mcp_dependencies: [maps]\nskill_dependencies: [summary]\nmetadata:")
        draft = await self.http.post("import/prepare", files={"file": ("SKILL.md", body)})
        installed = (await self.confirm(draft.json())).json()
        options = {"selected": ["summary"], "preload": ["summary"]}
        loaded = await self.runtime(**options)
        self.assertEqual([s.slug for s in loaded.current() if s.content], ["summary", "data-check"])
        self.assertTrue(loaded.tool_allowed("web_search", None, {}))
        self.assertTrue(loaded.tool_allowed("lookup", "maps", {}))

        lazy = await self.runtime(selected=["summary"])
        self.assertFalse(lazy.tool_allowed("web_search", None, {}))
        self.assertFalse(lazy.tool_allowed("lookup", "maps", {}))
        self.assertTrue(lazy.tool_allowed("other", None, {}))
        unselected = await self.runtime(selected=[])
        self.assertFalse(unselected.tool_allowed("lookup", "maps", {}))
        runtime = SimpleNamespace(context=SimpleNamespace(skill_runtime=lazy))
        call = {"id": "read", "name": "read_file", "args": {"file_path": "/skill/summary/SKILL.md"}}
        request = SimpleNamespace(runtime=runtime, tool_call=call)
        message = ToolMessage(content="instructions", tool_call_id="read")
        original = Command(update={"messages": [message], "other": 1}, goto="next")
        result = await SkillMiddleware().awrap_tool_call(request, AsyncMock(return_value=original))
        self.assertEqual((result.goto, result.update["other"]), ("next", 1))
        self.assertNotIn("activated_skills", original.update)
        self.assertTrue(lazy.tool_allowed("lookup", "maps", result.update))
        self.assertTrue(lazy.tool_allowed("web_search", None, result.update))
        next_run = await self.runtime(selected=["summary"])
        self.assertFalse(next_run.tool_allowed("lookup", "maps", result.update))

        await self.http.patch("data-check", json={"enabled": False, "expected_revision": installed["revision"]})
        self.assertFalse(loaded.tool_allowed("lookup", "maps", {}))
        self.assertFalse(lazy.tool_allowed("web_search", None, result.update))
        incomplete = await self.runtime(**options)
        self.assertFalse(incomplete.tool_allowed("web_search", None, {}))
        self.assertFalse(incomplete.preloaded)

    async def test_only_successful_manifest_reads_activate_skills(self):
        await self.confirm(await self.draft())
        runtime = SimpleNamespace(context=SimpleNamespace(skill_runtime=await self.runtime()))
        middleware = SkillMiddleware()
        path = "/skill/data-check/SKILL.md"
        message = ToolMessage(content=DOC, tool_call_id="read")
        for name, file_path, limit, output in (
            ("read_file", path, 1, ToolMessage(content="failed", status="error", tool_call_id="read")),
            ("read_file", path, 1, Command(update={"messages": []})),
            ("read_file", path, 0, message),
            ("read_file", "/skill/data-check/scripts/test.py", 1, message),
            ("read_file", "/skill/unknown/SKILL.md", 1, message),
            ("read_file", "/skill/data-check/../data-check/SKILL.md", 1, message),
            ("read_file", "/workspace/data-check/SKILL.md", 1, message),
            ("grep", path, 1, message),
        ):
            with self.subTest(name=name, file_path=file_path, limit=limit):
                call = {"id": "read", "name": name, "args": {"file_path": file_path, "limit": limit}}
                request = SimpleNamespace(runtime=runtime, tool_call=call)
                self.assertIs(middleware.wrap_tool_call(request, Mock(return_value=output)), output)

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
        runtime = await self.runtime()
        context = BaseContext(uid="alice", thread_id="t", run_id="run", skill_root=runtime.root)
        context.skill_runtime = runtime
        backend = create_composite_backend(context, include_memory=False)
        path = "/skill/data-check/SKILL.md"
        self.assertEqual((await backend.aread(path)).file_data["content"], DOC)
        self.assertTrue((await backend.awrite("/skill/x", "bad")).error)
        middleware = SkillMiddleware()
        request = ModelRequest(
            model=object(), messages=[], runtime=SimpleNamespace(context=context), system_message=SystemMessage("base"),
            state={"skills_metadata": [], "skills_load_errors": ["stale"]},
        )
        handler = AsyncMock()
        await middleware.awrap_model_call(request, handler)
        first = handler.await_args.args[0]
        self.assertIn("### 共享技能", first.system_message.text)
        self.assertIn("Inspect columns", first.system_message.text)
        self.assertIn(path, first.system_message.text)
        self.assertNotIn("Read the table", first.system_message.text)
        self.assertNotIn("stale", first.system_message.text)
        self.assertEqual(request.state["skills_load_errors"], ["stale"])
        sync_handler = Mock()
        middleware.wrap_model_call(request, sync_handler)
        self.assertEqual(sync_handler.call_args.args[0].system_message.text, first.system_message.text)
        context.skill_runtime = await self.runtime(preload=["data-check"])
        self.assertIn("Read the table.", context.skill_runtime.current()[0].content)
        self.user = self.admin
        result = await self.http.patch("data-check", json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["content_hash"], skill["content_hash"])
        self.assertTrue((await backend.aread(path)).error)
        resumed = request.override(state=first.state)
        await middleware.awrap_model_call(resumed, handler)
        middleware.wrap_model_call(resumed, sync_handler)
        for current in (handler.await_args.args[0], sync_handler.call_args.args[0]):
            self.assertEqual(current.system_message.text, "base")
            self.assertEqual(current.state["skills_metadata"], [])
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
        model = Model(responses=[
            AIMessage(content="", tool_calls=[
                {"name": "read_file", "args": {"file_path": "/skill/data-check/SKILL.md"}, "id": f"read-{index}"}
                for index in range(2)
            ]),
            AIMessage(content="reviewed"),
            AIMessage(content="ok"),
        ])
        module = "backend.services.agent_service.buildin.subagents.subagent_graph"
        with (
            patch("backend.services.agent_service.middlewares.authorization.require_execution", AsyncMock(return_value={})),
            patch(f"{module}.get_mcp_tools", AsyncMock(return_value=[])),
            patch(f"{module}.load_chat_model", AsyncMock(return_value=model)),
            patch.object(agent, "get_checkpointer", return_value=saver),
            patch.object(agent, "get_store", return_value=store),
        ):
            for turn in ("first", "second"):
                runtime = await self.runtime("child")
                context = SubAgentContext(
                    uid="alice",
                    thread_id="t",
                    run_id=turn,
                    skill_root=runtime.root,
                    system_prompt="Review.",
                )
                context.skill_runtime = runtime
                graph = await agent.get_agent(context)
                output = await graph.ainvoke(
                    {"messages": [HumanMessage(content="query")]}, {"configurable": {"thread_id": "t"}}, context=context
                )
                if turn == "first":
                    self.assertEqual(output["messages"][-2].name, "read_file")
                    self.assertIn("Read the table.", output["messages"][-2].text)
                    self.assertNotIn("Read the table.", calls[0])
                    self.assertEqual(output["activated_skills"]["slugs"], ["data-check"])
                    self.assertNotIn("已激活", calls[0])
                    self.assertIn("已激活", calls[1])
                    result = await self.http.patch(
                        "data-check", json={"expected_revision": installed["revision"], "enabled": False}
                    )
                    self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(output["activated_skills"]["slugs"], [])
        self.assertIn("Inspect columns", calls[0])
        self.assertEqual(len(calls), 3)
        self.assertNotIn("Inspect columns", calls[-1])

    async def test_revoked_snapshot_cannot_preload_a_replacement_and_large_manifests_stay_lazy(self):
        previous = (await self.confirm(await self.draft())).json()
        old = await self.runtime(preload=["data-check"])
        self.assertIn("Read the table.", old.current()[0].content)
        response = await self.http.delete(f"data-check?expected_revision={previous['revision']}")
        self.assertEqual(response.status_code, 204)
        await self.confirm(await self.draft())
        self.assertTrue((await self.runtime()).current())
        self.assertEqual(old.current(), ())

        directory = self.root / "skills" / "big"
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(DOC.replace("data-check", "big") + "x" * 65536)
        large = await self.runtime(selected=["big"], preload=["big"])
        self.assertEqual(large.current()[0].slug, "big")
        self.assertIsNone(large.current()[0].content)
        self.assertNotIn("preload_content_hash", large.snapshot()[0])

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
