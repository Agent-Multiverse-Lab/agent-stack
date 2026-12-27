"""数据库 Agent 列表的查询、认证和更新边界。"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.agents.management import agent_router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import Agent, ModelProvider, Skill, SkillAgent
from backend.services.agent_service.repositories.agent_repository import AgentRepository


class SessionAdapter:
    """通过同步 SQLite Session 执行仓储的实际 SQL。"""

    def __init__(self, session):
        self.session = session

    async def execute(self, statement):
        return self.session.execute(statement)

    async def commit(self):
        self.session.commit()

    async def refresh(self, instance):
        self.session.refresh(instance)


class AgentListTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        self.engine = engine
        for table in (Agent, Skill, SkillAgent):
            table.__table__.create(engine)
        session = Session(engine)
        self.addCleanup(session.close)
        self.db = SessionAdapter(session)
        self.repository = AgentRepository(self.db)
        records = (
            ("z_disabled_child", True, True, False),
            ("Z_disabled_main", False, True, False),
            ("LeaderAgent", False, False, True),
            ("m_internal_child", True, True, True),
            ("A_database_main", False, True, True),
            ("a_public_child", True, False, True),
        )
        for slug, is_subagent, internal_only, enabled in records:
            session.add(
                Agent(
                    slug=slug,
                    backend_id="SubAgentGraph" if is_subagent else "LeaderAgent",
                    name=f"数据库名称 {slug}",
                    description=f"数据库描述 {slug}",
                    internal_only=internal_only,
                    enabled=enabled,
                    agent_config={"system_prompt": "private-system-prompt"},
                )
            )
        session.flush()

    def create_app(self, *, authenticated=False):
        async def override_db():
            return self.db

        async def override_user():
            return SimpleNamespace(id=1, uid="user-1", email="viewer@example.test")

        app = FastAPI()
        app.include_router(agent_router, prefix="/api")
        app.dependency_overrides[get_db] = override_db
        if authenticated:
            app.dependency_overrides[get_current_user] = override_user
        return app

    async def test_mcp_settings_expose_names_only_and_require_admin_to_bind(self):
        self.enterContext(patch("backend.services.extension_service.mcp.service._CONNECTIONS", {
            "reports": {"headers": {"Authorization": "hidden-token"}}, "docs": {},
        }))
        self.enterContext(patch.object(config, "admin_emails", "admin@example.test"))
        path = "/api/agent/LeaderAgent/mcp"
        index = "/api/agent/settings/mcp"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.create_app()), base_url="http://test") as client:
            self.assertEqual((await client.get(index)).status_code, 401)
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            settings = await client.get(index)
            self.assertEqual(settings.json()["servers"], ["docs", "reports"])
            self.assertNotIn("hidden-token", settings.text)
            self.assertNotIn("private-system-prompt", settings.text)
            self.assertEqual((await client.put(path, json={"servers": ["docs"]})).status_code, 403)
            config.admin_emails = "viewer@example.test"
            for invalid in ({}, {"servers": []}, {"servers": ["unknown"]}, {"servers": ["docs", "docs"]},
                            {"servers": None, "url": "invalid"}):
                self.assertEqual((await client.put(path, json=invalid)).status_code, 422)
            self.assertEqual((await client.put("/api/agent/missing/mcp", json={"servers": None})).status_code, 404)
            self.assertEqual((await client.put(path, json={"servers": ["docs"]})).json(), ["docs"])
            agents = (await client.get(index)).json()["agents"]
            self.assertEqual(next(a for a in agents if a["id"] == "LeaderAgent")["mcps"], ["docs"])
            record = await self.repository.get_by_slug("LeaderAgent")
            self.assertEqual(record.agent_config, {"system_prompt": "private-system-prompt", "mcps": ["docs"]})
            self.assertEqual((await client.put(path, json={"servers": None})).json(), [])
            self.assertEqual((await self.repository.get_by_slug("LeaderAgent")).agent_config["mcps"], [])

    async def test_admin_can_bind_and_clear_enabled_collaboration_model(self):
        self.enterContext(patch.object(config, "admin_emails", "admin@example.test"))
        ModelProvider.__table__.create(self.engine)
        provider = ModelProvider(
            provider_id="deepseek", name="DeepSeek", base_url="https://provider.example.invalid",
            protocol="openai_compatible", is_enabled=True,
            enabled_models=[
                {"model_id": "deepseek-v4-flash", "category": "chat"},
                {"model_id": "embedding", "category": "embedding"},
            ],
        )
        self.db.session.add(provider)
        self.db.session.flush()
        path = "/api/agent/LeaderAgent/model"
        spec = "deepseek:deepseek-v4-flash"
        payload = {"expected_model_spec": None, "model_spec": spec}
        record = await self.repository.get_by_slug("LeaderAgent")
        snapshot = record.agent_config
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.create_app()), base_url="http://test") as client:
            self.assertEqual((await client.put(path, json=payload)).status_code, 401)
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            self.assertEqual((await client.put(path, json=payload)).status_code, 403)
            config.admin_emails = "viewer@example.test"
            for invalid in (
                {"expected_model_spec": None}, {"model_spec": spec}, {**payload, "tools": []},
                {**payload, "model_spec": "broken"}, {**payload, "model_spec": "deepseek:embedding"},
                {**payload, "model_spec": "deepseek:unknown"}, {**payload, "model_spec": "unknown:chat"},
            ):
                self.assertEqual((await client.put(path, json=invalid)).status_code, 422)
            self.assertEqual((await client.put("/api/agent/missing/model", json=payload)).status_code, 404)
            self.assertEqual((await client.put(path, json=payload)).status_code, 204)
            self.assertNotIn("model_spec", snapshot)
            self.assertEqual(record.agent_config, {**snapshot, "model_spec": spec})
            detail = (await client.get("/api/agent/LeaderAgent")).json()
            self.assertEqual(f"{detail['provider_id']}:{detail['model']}", spec)
            stale = await client.put(path, json={"expected_model_spec": None, "model_spec": None})
            self.assertEqual(stale.status_code, 409)
            self.assertNotIn(spec, stale.text)
            provider.is_enabled = False
            self.db.session.flush()
            disabled = await client.put(path, json={**payload, "expected_model_spec": spec})
            self.assertEqual(disabled.status_code, 422)
            clear = await client.put(path, json={"expected_model_spec": spec, "model_spec": None})
            self.assertEqual(clear.status_code, 204)
            self.assertEqual(record.agent_config, snapshot)
            detail = (await client.get("/api/agent/LeaderAgent")).json()
            self.assertEqual((detail["provider_id"], detail["model"]), ("", ""))

    async def test_admin_can_edit_summary_with_snapshot_and_template_validation(self):
        self.enterContext(patch.object(config, "admin_emails", "admin@example.test"))
        path = "/api/agent/LeaderAgent/summary"
        expected = {
            "summary_threshold": 100, "summary_keep_messages": 10, "summary_tool_result_token_limit": 300,
            "summary_prompt": "",
        }
        summary = {
            "summary_threshold": 64, "summary_keep_messages": 8, "summary_tool_result_token_limit": 0,
            "summary_prompt": "摘要 {{标签}}\n{messages}",
        }
        payload = {"expected": expected, "summary": summary}
        record = await self.repository.get_by_slug("LeaderAgent")
        record.agent_config = {**record.agent_config, "mcps": ["docs"], "model_spec": "deepseek:deepseek-v4-flash"}
        self.db.session.flush()
        snapshot = record.agent_config
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.create_app()), base_url="http://test") as client:
            self.assertEqual((await client.put(path, json=payload)).status_code, 401)
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            self.assertEqual((await client.put(path, json=payload)).status_code, 403)
            config.admin_emails = "viewer@example.test"
            for invalid in ({"summary": summary}, {"expected": expected}, {**payload, "system_prompt": "replace"}):
                self.assertEqual((await client.put(path, json=invalid)).status_code, 422)
            for invalid in (
                {"summary_threshold": 0}, {"summary_threshold": 2**31}, {"summary_keep_messages": 0},
                {"summary_keep_messages": True}, {"summary_keep_messages": 2.5}, {"summary_keep_messages": "5"},
                {"summary_tool_result_token_limit": -1}, {"model_spec": "override"}, {"mcps": []},
                *({"summary_prompt": value} for value in (
                    "missing", "{{messages}}", "{messages}{messages}", "{messages!r}", "{messages[0]}",
                    "{messages:5000}", "{messages.__class__}", "{messages}\0", "{messages}{", "x" * 65536 + "{messages}",
                )),
            ):
                bad = {**payload, "summary": {**summary, **invalid}}
                self.assertEqual((await client.put(path, json=bad)).status_code, 422)
            self.assertEqual((await client.put("/api/agent/missing/summary", json=payload)).status_code, 404)
            self.assertEqual((await client.put(path, json=payload)).status_code, 204)
            self.assertNotIn("summary_prompt", snapshot)
            self.assertEqual(record.agent_config, {**snapshot, **summary})
            context = (await client.get("/api/agent/LeaderAgent")).json()
            self.assertEqual({key: context[key] for key in summary}, summary)
            self.assertEqual(context["summary_prompt"].format(messages="历史"), "摘要 {标签}\n历史")
            stale = await client.put(path, json={"expected": expected, "summary": expected})
            self.assertEqual(stale.status_code, 409)
            self.assertNotIn("标签", stale.text)
            reset = await client.put(path, json={"expected": summary, "summary": expected})
            self.assertEqual(reset.status_code, 204)
            self.assertEqual(record.agent_config, {**snapshot, **expected})

    async def test_only_admin_can_change_prompt_without_overwriting_other_edits(self):
        self.enterContext(patch.object(config, "admin_emails", "admin@example.test"))
        path = "/api/agent/LeaderAgent/prompt"
        payload = {"expected_system_prompt": "private-system-prompt", "system_prompt": "  第一行\n第二行  "}
        record = await self.repository.get_by_slug("LeaderAgent")
        record.agent_config = {**record.agent_config, "mcps": ["docs"], "summary_threshold": 64}
        self.db.session.flush()
        snapshot = record.agent_config
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.create_app()), base_url="http://test") as client:
            self.assertEqual((await client.put(path, json=payload)).status_code, 401)
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            self.assertEqual((await client.put(path, json=payload)).status_code, 403)
            config.admin_emails = "viewer@example.test"
            for invalid in (
                {}, {"system_prompt": "unguarded"}, {**payload, "system_prompt": None},
                {**payload, "system_prompt": "x" * 65537}, {**payload, "system_prompt": "bad\0text"},
                {**payload, "tools": []}, {**payload, "model_spec": "override"},
            ):
                self.assertEqual((await client.put(path, json=invalid)).status_code, 422)
            self.assertEqual((await client.put("/api/agent/missing/prompt", json=payload)).status_code, 404)
            self.assertEqual((await client.put(path, json=payload)).status_code, 204)
            stale = await client.put(path, json={**payload, "system_prompt": "stale"})
            self.assertEqual(stale.status_code, 409)
            self.assertNotIn("第一行", stale.text)
            self.assertEqual(snapshot["system_prompt"], "private-system-prompt")
            self.assertEqual(record.agent_config, {**snapshot, "system_prompt": payload["system_prompt"]})
            detail = (await client.get("/api/agent/LeaderAgent")).json()
            self.assertEqual(detail["system_prompt"], payload["system_prompt"])
            reset = {"expected_system_prompt": detail["system_prompt"], "system_prompt": ""}
            self.assertEqual((await client.put(path, json=reset)).status_code, 204)
            self.assertEqual(record.agent_config, {**snapshot, "system_prompt": ""})

    async def test_visibility_and_enabled_are_independent_of_graph(self):
        agents = await self.repository.list_agents(include_disabled=True)
        self.assertEqual(len(agents), 6)
        self.assertEqual([a.slug for a in agents if not a.enabled], ["Z_disabled_main", "z_disabled_child"])
        public = await self.repository.list_agents(public_only=True)
        self.assertEqual([row.slug for row in public], ["LeaderAgent", "a_public_child"])
        self.assertIsNotNone(await self.repository.get_by_slug_for_run_type("LeaderAgent", "subagent"))
        self.assertIsNotNone(await self.repository.get_by_slug_for_run_type("a_public_child", "chat"))
        self.assertIsNone(await self.repository.get_by_slug_for_run_type("Z_disabled_main"))
        self.assertIsNone(await self.repository.get_by_slug_for_run_type("z_disabled_child", "subagent"))
        self.assertIsNone(await self.repository.get_by_slug_for_run_type("m_internal_child", "chat"))
        self.assertIsNotNone(await self.repository.get_by_slug_for_run_type("m_internal_child", "subagent"))

    async def test_list_agents_requires_authentication_and_returns_database_entities(self):
        app = self.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            self.assertEqual((await client.get("/api/agent")).status_code, 401)
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.get("/api/agent")
        self.assertEqual(response.status_code, 200)
        items = response.json()
        self.assertEqual([r["id"] for r in items], ["A_database_main", "LeaderAgent", "Z_disabled_main", "a_public_child", "m_internal_child", "z_disabled_child"])
        self.assertEqual([r["id"] for r in items if not r["internal_only"]], ["LeaderAgent", "a_public_child"])
        for row in items:
            self.assertEqual(set(row), {"id", "name", "description", "internal_only", "enabled"})
            self.assertEqual(row["name"], f"数据库名称 {row['id']}")
            self.assertEqual(row["description"], f"数据库描述 {row['id']}")
        self.assertEqual([r["id"] for r in items if not r["enabled"]], ["Z_disabled_main", "z_disabled_child"])
        self.assertNotIn("private-system-prompt", response.text)
        self.assertNotIn("agent_config", response.text)
        self.assertNotIn("backend_id", response.text)

    async def test_empty_database_returns_empty_list(self):
        self.db.session.query(Agent).delete()
        self.db.session.flush()
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.get("/api/agent")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    async def test_context_returns_stored_configuration_and_base_defaults(self):
        row = await self.repository.get_by_slug("z_disabled_child")
        row.agent_config = {
            "system_prompt": "Stored prompt", "model_spec": "provider:custom",
            "summary_threshold": 64, "mcps": ["documents"],
        }
        self.db.session.flush()
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.get("/api/agent/z_disabled_child")
            self.assertEqual((await client.get("/api/agent/missing")).status_code, 404)
        self.assertEqual(response.status_code, 200)
        context = response.json()
        self.assertEqual(context["system_prompt"], "Stored prompt")
        self.assertEqual(context["provider_id"], "provider")
        self.assertEqual(context["model"], "custom")
        self.assertEqual(context["summary_threshold"], 64)
        self.assertEqual(context["summary_keep_messages"], 10)
        self.assertEqual(context["summary_tool_result_token_limit"], 300)
        self.assertEqual(context["mcps"], ["documents"])
        self.assertEqual(set(context["tools"]), {
            "create_session", "list_sessions", "submit_input", "get_result", "wait_inputs", "send_message", "wait_sessions",
            "list_agents", "spawn_agent", "send_task", "get_turn", "wait_for_turns", "cancel_turn",
            "install_skill", "mark_for_improvement", "ocr_parse_file", "web_fetch",
            "list_kbs", "knowledge_search", "search_file", "find_kb_document", "open_kb_document", "web_search",
        })
        self.assertNotIn("tools", row.agent_config)
        self.assertEqual(context["skill_root"], "/skill")
        self.assertEqual(context["skills"], [])
        self.assertTrue({"uid", "thread_id", "run_id", "request_id"}.isdisjoint(context))
        app = self.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            self.assertEqual((await client.get("/api/agent/z_disabled_child")).status_code, 401)

    async def test_context_of_unregistered_backend_only_shows_stored_tools(self):
        row = await self.repository.get_by_slug("z_disabled_child")
        row.backend_id = "retired-graph"
        row.agent_config = {"tools": ["stored_tool"]}
        self.db.session.flush()
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.get("/api/agent/z_disabled_child")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["tools"], ["stored_tool"])
        self.assertEqual(response.json()["skills"], [])

    async def test_context_without_model_binding_returns_empty_model_fields(self):
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.get("/api/agent/LeaderAgent")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["provider_id"], "")
        self.assertEqual(response.json()["model"], "")
        self.assertEqual(response.json()["system_prompt"], "private-system-prompt")
        self.assertIn("spawn_agent", response.json()["tools"])
        self.assertIn("ask_user", response.json()["tools"])

    async def test_partial_update_persists_and_preserves_role_and_configuration(self):
        row = await self.repository.get_by_slug("z_disabled_child")
        protected_fields = (
            "id", "slug", "backend_id", "internal_only", "agent_config", "created_at",
        )
        original = {field: getattr(row, field) for field in protected_fields}
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.put("/api/agent/z_disabled_child", json={"name": "  修改后的子 Agent  "})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json(),
                {
                    "id": "z_disabled_child",
                    "name": "修改后的子 Agent",
                    "description": "数据库描述 z_disabled_child",
                    "internal_only": True,
                    "enabled": False,
                },
            )
            items = (await client.get("/api/agent")).json()
            saved = next(item for item in items if item["id"] == "z_disabled_child")
            self.assertEqual(saved, response.json())
            response = await client.put("/api/agent/z_disabled_child", json={"description": "", "enabled": True})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["name"], "修改后的子 Agent")
            self.assertEqual(response.json()["description"], "")
            self.assertTrue(response.json()["enabled"])
            self.assertNotIn("private-system-prompt", response.text)

        with Session(self.engine) as observer:
            persisted = observer.get(Agent, original["id"])
            self.assertEqual(persisted.name, "修改后的子 Agent")
            self.assertEqual(persisted.description, "")
            self.assertTrue(persisted.enabled)
            self.assertEqual({field: getattr(persisted, field) for field in protected_fields}, original)

    async def test_top_level_and_database_only_agents_can_be_updated(self):
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.put(
                "/api/agent/LeaderAgent",
                json={"name": "数据库主 Agent", "description": "修改后的主 Agent 描述", "enabled": False},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["name"], "数据库主 Agent")
            self.assertFalse(response.json()["internal_only"])
            self.assertFalse(response.json()["enabled"])
            response = await client.put("/api/agent/A_database_main", json={"name": "仅数据库中的 Agent"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["name"], "仅数据库中的 Agent")
            self.assertTrue(response.json()["enabled"])

        self.assertIsNone(await self.repository.get_by_slug_for_run_type("LeaderAgent"))
        self.assertEqual([a.slug for a in await self.repository.list_agents(public_only=True)], ["a_public_child"])
        with Session(self.engine) as observer:
            rows = {row.slug: row for row in observer.query(Agent).all()}
            self.assertEqual(rows["LeaderAgent"].description, "修改后的主 Agent 描述")
            self.assertEqual(rows["A_database_main"].name, "仅数据库中的 Agent")
            self.assertEqual(rows["A_database_main"].description, "数据库描述 A_database_main")

    async def test_updates_require_authentication_and_missing_agent_returns_404(self):
        app = self.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.put("/api/agent/LeaderAgent", json={"name": "拒绝未认证修改"})
            self.assertEqual(response.status_code, 401)
        app = self.create_app(authenticated=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.put("/api/agent/missing_agent", json={"enabled": False})
            self.assertEqual(response.status_code, 404)
        self.assertEqual((await self.repository.get_by_slug("LeaderAgent")).name, "数据库名称 LeaderAgent")
        self.assertIsNone(await self.repository.get_by_slug("missing_agent"))

    async def test_invalid_and_structural_updates_are_rejected_without_mutation(self):
        app = self.create_app(authenticated=True)
        invalid = [
            {}, {"name": None}, {"description": None}, {"enabled": None},
            {"name": ""}, {"name": "  \t\n  "}, {"name": "x" * 129},
            {"name": 123}, {"description": 123}, {"enabled": "false"}, {"enabled": 1},
        ]
        for field, value in (
            ("id", "forged"), ("slug", "forged"), ("role", "orchestrator"),
            ("is_subagent", False), ("backend_id", "LeaderAgent"), ("internal_only", False),
            ("agent_config", {"system_prompt": "forged"}), ("unknown", "forged"),
        ):
            invalid.append({"name": "不可保存的名称", field: value})
        row = await self.repository.get_by_slug("m_internal_child")
        original = {column.name: getattr(row, column.name) for column in Agent.__table__.columns}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            for payload in invalid:
                with self.subTest(payload=payload):
                    response = await client.put("/api/agent/m_internal_child", json=payload)
                    self.assertEqual(response.status_code, 422)
        self.db.session.expire_all()
        persisted = await self.repository.get_by_slug("m_internal_child")
        self.assertEqual({column.name: getattr(persisted, column.name) for column in Agent.__table__.columns}, original)
