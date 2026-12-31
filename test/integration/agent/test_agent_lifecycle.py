"""通过管理入口创建共享角色，在独立事务中验证聊天、协作和复制边界。"""

import unittest
from types import SimpleNamespace

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.agents.lifecycle import router as lifecycle_router
from backend.api.router.agents.management import agent_router
from backend.api.router.controller_v1.agents.directory import router as directory_router
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import Agent, AgentSession, Skill, SkillAgent
from backend.services.agent_service.buildin import get_agent_class
from backend.services.agent_service.repositories import AgentRepository
from test.support.mcp import mcp_servers
from test.support.sqlite import AsyncSessionAdapter, configure_test_auth

PATH = "/api/agent"
PUBLIC = "/api/v1/agents/"
CREATE = {"slug": "writer", "name": "  写作  ", "backend_id": "LeaderAgent", "internal_only": False}
COPY = {"slug": "editor", "name": "校对", "source_id": "writer"}


class AgentLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        for entity in (Agent, AgentSession, Skill, SkillAgent):
            entity.__table__.create(self.engine)
        configure_test_auth(self, admin_emails="admin@example.test")
        self.enterContext(mcp_servers("docs", "other"))
        self.user = SimpleNamespace(uid="me", email="admin@example.test")

        async def database():
            with Session(self.engine, expire_on_commit=False) as session:
                yield AsyncSessionAdapter(session)
                session.commit()

        self.app = FastAPI()
        self.app.include_router(lifecycle_router, prefix="/api")
        self.app.include_router(agent_router, prefix="/api")
        self.app.include_router(directory_router, prefix="/api/v1/agents")
        self.app.dependency_overrides[get_db] = database
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
        ))

    async def test_both_actions_check_admin_before_looking_up_source(self):
        self.user.email = "member@example.test"
        for expected in (403, 401):
            for payload in (CREATE, COPY):
                self.assertEqual((await self.client.post(PATH, json=payload)).status_code, expected)
            self.app.dependency_overrides.pop(get_current_user, None)
        with Session(self.engine) as session:
            self.assertIsNone(session.scalar(select(Agent)))

    async def test_disabled_by_default_and_public_only_while_enabled(self):
        result = await self.client.post(PATH, json=CREATE)
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.json(), {"id": "writer", "name": "写作", "description": "", "enabled": False, "internal_only": False})
        self.assertEqual((await self.client.get(PATH)).json(), [result.json()])
        self.assertEqual((await self.client.get(PUBLIC)).json(), [])
        enabled = await self.client.put(f"{PATH}/writer", json={"enabled": True})
        self.assertEqual((await self.client.get(PUBLIC)).json(), [enabled.json()])
        with Session(self.engine) as session:
            role = await AgentRepository(AsyncSessionAdapter(session)).get_by_slug_for_run_type("writer", "chat")
            self.assertEqual((role.backend_id, role.agent_config), ("LeaderAgent", {}))
            session.add(AgentSession(uid="me", thread_id="chat", agent_id=role.slug, title="已有会话", config_snapshot={"system_prompt": "历史"}))
            session.commit()
        self.assertEqual((await self.client.delete(f"{PATH}/writer")).status_code, 405)
        self.assertEqual((await self.client.put(f"{PATH}/writer", json={"enabled": False})).status_code, 200)
        self.assertEqual((await self.client.get(PUBLIC)).json(), [])
        with Session(self.engine) as session:
            history = session.scalar(select(AgentSession))
            self.assertEqual((history.agent_id, history.config_snapshot), ("writer", {"system_prompt": "历史"}))
            self.assertFalse(session.scalar(select(Agent)).enabled)

    async def test_public_specialist_can_be_copied_without_implicitly_enabling_the_copy(self):
        created = await self.client.post(PATH, json={**CREATE, "backend_id": "SubAgentGraph", "enabled": True})
        self.assertEqual(created.status_code, 201)
        slug = "a-" + "b" * 62
        copied = await self.client.post(PATH, json={**COPY, "slug": slug})
        self.assertEqual(copied.status_code, 201)
        self.assertFalse(copied.json()["enabled"])
        self.assertFalse(copied.json()["internal_only"])
        self.assertEqual((await self.client.get(PUBLIC)).json(), [created.json()])
        with Session(self.engine) as session:
            self.assertEqual(session.scalar(select(Agent.backend_id).where(Agent.slug == slug)), "SubAgentGraph")

    async def test_copy_preserves_internal_scope_and_only_shared_runtime_fields(self):
        shared = {
            "system_prompt": "核对资料", "summary_prompt": "精简", "summary_threshold": 64,
            "summary_keep_messages": 8, "summary_tool_result_token_limit": 300,
            "require_mcp_tools": True, "mcps": ["docs"],
        }
        original = {
            **shared, "uid": "private", "model_spec": "private:model", "skill_root": "/private",
            "tools": [{"token": "private"}], "unknown": "private",
        }
        with Session(self.engine) as session:
            source = Agent(slug="writer", name="写作", internal_only=True, backend_id="SubAgentGraph", agent_config=original)
            session.add(Skill(uid="other", slug="private", name="private", visibility="private", agents=[source]))
            session.commit()

        result = await self.client.post(PATH, json={**COPY, "enabled": True, "description": "检查引文"})
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.json(), {"id": "editor", "name": "校对", "description": "检查引文", "enabled": True, "internal_only": True})
        self.assertEqual((await self.client.get(PUBLIC)).json(), [])
        with Session(self.engine) as session:
            repository = AgentRepository(AsyncSessionAdapter(session))
            self.assertIsNone(await repository.get_by_slug_for_run_type("editor", "chat"))
            copied = await repository.get_by_slug_for_run_type("editor", "subagent")
            self.assertEqual((copied.backend_id, copied.agent_config), ("SubAgentGraph", shared))
            context = get_agent_class(copied.backend_id).agent_context.from_run(
                uid="me", thread_id="thread", run_id="run", request_id="request", model_spec="offline:stub", defaults=copied.agent_config,
            )
            self.assertEqual((context.uid, context.system_prompt, context.mcps), ("me", "核对资料", ["docs"]))
            self.assertEqual(session.scalars(select(SkillAgent.agent_id)).all(), [(await repository.get_by_slug("writer")).id])
        self.assertEqual((await self.client.put(f"{PATH}/editor/mcp", json={"servers": ["other"]})).status_code, 200)
        with Session(self.engine) as session:
            self.assertEqual(session.scalar(select(Agent).where(Agent.slug == "writer")).agent_config, original)

    async def test_invalid_requests_and_conflicts_never_overwrite(self):
        for invalid in (
            {}, {"slug": "writer", "name": "写作", "backend_id": "LeaderAgent"},
            *({**CREATE, "slug": slug} for slug in ("", "../bad", "Bad", "0bad", "a b", "a" * 65)),
            *({**CREATE, "name": name} for name in (None, 1, "  ", "x" * 129, "a\nb")),
            *({**CREATE, "description": value} for value in ("x" * 2001, "a\x00b", None)),
            {**CREATE, "enabled": 1}, {**CREATE, "internal_only": "false"}, {**CREATE, "backend_id": "unknown"},
            {**CREATE, "agent_config": {"uid": "other"}}, {**CREATE, "visibility": "private"},
            {**COPY, "backend_id": "LeaderAgent"}, {**COPY, "internal_only": False}, {**COPY, "source_id": None},
        ):
            response = await self.client.post(PATH, json=invalid)
            self.assertEqual(response.status_code, 422, invalid)
        self.assertEqual((await self.client.post(PATH, json=COPY)).status_code, 404)
        self.assertEqual((await self.client.get(PATH)).json(), [])
        created = await self.client.post(PATH, json=CREATE)
        self.assertEqual(created.status_code, 201)
        for slug in ("writer", "search_agent", "leaderagent", "settings"):
            result = await self.client.post(PATH, json={**CREATE, "slug": slug, "name": "覆盖"})
            self.assertEqual(result.status_code, 409, slug)
        self.assertEqual((await self.client.get(PATH)).json(), [created.json()])

    async def test_retired_preset_names_are_available_for_custom_roles(self):
        for slug in ("citation_agent", "image_processing_agent"):
            result = await self.client.post(PATH, json={**CREATE, "slug": slug})
            self.assertEqual(result.status_code, 201, result.text)
            self.assertEqual(result.json()["id"], slug)
            with Session(self.engine) as session:
                role = session.scalar(select(Agent).where(Agent.slug == slug))
                self.assertEqual((role.backend_id, role.agent_config), ("LeaderAgent", {}))

    async def test_invalid_source_is_rejected_without_echoing_its_configuration(self):
        for backend, settings in (
            ("retired", {}), ("LeaderAgent", {"system_prompt": {"secret": "private"}}),
            ("SubAgentGraph", {"mcps": [" "]}), ("SubAgentGraph", {"mcps": ["docs", "docs"]}),
            ("SubAgentGraph", {"mcps": ["docs", "retired-private"]}),
            ("SubAgentGraph", {"require_mcp_tools": "false"}), ("LeaderAgent", {"require_mcp_tools": True}),
            ("LeaderAgent", {"summary_threshold": True}),
        ):
            with Session(self.engine) as session:
                session.merge(Agent(id=1, slug="writer", name="写作", backend_id=backend, agent_config={**settings, "token": "private"}))
                session.commit()
            response = await self.client.post(PATH, json=COPY)
            self.assertEqual(response.status_code, 422, (backend, settings))
            self.assertNotIn("private", response.text)
        self.assertEqual([role["id"] for role in (await self.client.get(PATH)).json()], ["writer"])
