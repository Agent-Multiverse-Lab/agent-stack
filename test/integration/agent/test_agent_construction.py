import asyncio
import importlib.util
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import ToolException
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import backend.services.agent_service.buildin as agent
from backend.infrastructure.database.models import Agent
from backend.services.agent_service.base_agent import BaseAgent
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.buildin.leader.agent import LeaderAgent
from backend.services.agent_service.buildin.leader.context import LeaderAgentContext
from backend.services.agent_service.buildin.subagents import SubAgentContext, SubAgentGraph
from backend.services.agent_service.errors import AgentRunTimeOut
from backend.services.agent_service.execution import runner as thread_service
from backend.services.agent_service.execution import runs as agent_run_service
from backend.services.agent_service.library import AgentLibrary
from backend.services.agent_service.library.leader import LEADER_AGENT
from backend.services.agent_service.library.subagents import CITATION_AGENT, SEARCH_AGENT, SUBAGENTS
from backend.services.agent_service.middlewares import SkillMiddleware
from backend.services.agent_service.repositories.agent_repository import AgentRepository
from backend.services.extension_service.tools.builtin.collaboration import COLLABORATION_TOOLS
from backend.worker import lifespan as worker_lifespan
from test import PROJECT_ROOT


class SessionAdapter:
    """用实际 SQLite SQL 验证 repository，异步入口保持不变。"""

    def __init__(self, session):
        self.session = session

    async def execute(self, statement, **kwargs):
        return self.session.execute(statement, **kwargs)


class AgentClassTest(unittest.TestCase):
    def test_resolve_exact_backend_class_names(self):
        for expected in (LeaderAgent, SubAgentGraph):
            resolved = agent.get_agent_class(expected.__name__)
            self.assertIs(resolved, expected)
            self.assertTrue(issubclass(resolved, BaseAgent))
        for backend_id in ("", "leaderagent", "search_agent", "os.system", "UnknownAgent"):
            with self.subTest(backend_id=backend_id), self.assertRaisesRegex(ValueError, "未知 Agent backend"):
                agent.get_agent_class(backend_id)


class AgentConstructionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Agent.__table__.create(engine)
        session = Session(engine)
        self.addCleanup(session.close)
        self.db = SessionAdapter(session)
        self.repository = AgentRepository(self.db)
        for definition in (SEARCH_AGENT, CITATION_AGENT):
            await self.repository.ensure_agent(definition=definition)
        await self.repository.ensure_agent(definition=LEADER_AGENT)

    async def runtime(self, slug, run_type="subagent"):
        agent_session = SimpleNamespace(agent_id=slug)
        agent_sessions = SimpleNamespace(
            get_agent_session_by_thread_id_for_user=AsyncMock(return_value=agent_session),
        )
        with (
            patch.object(thread_service, "AgentSessionRepository", return_value=agent_sessions),
            patch.object(thread_service.SkillService, "prepare_for_run", AsyncMock(return_value=SimpleNamespace(root="/skills/run"))),
        ):
            _, record, instance, _ = await thread_service._build_agent_runtime(
                agent_slug=slug,
                user=SimpleNamespace(uid="user-1"),
                thread_id="thread-1",
                db=self.db,
                run_id="run-1", request_id="request-1",
                run_type=run_type,
                model_spec="dashscope:qwen3.5-plus",
            )
        return record, instance

    async def test_worker_creates_missing_agents_and_preserves_all_existing_fields(self):
        existing = {}
        for definition in (SEARCH_AGENT, LEADER_AGENT):
            row = await self.repository.get_by_slug(definition.slug)
            row.name = f"custom {definition.slug}"
            row.description = "database description"
            row.agent_config = {"system_prompt": "database prompt", "model_spec": "custom:model"}
            row.backend_id = "LeaderAgent" if definition is SEARCH_AGENT else "SubAgentGraph"
            row.internal_only = definition is LEADER_AGENT
            row.enabled = definition is LEADER_AGENT
        self.db.session.flush()
        for definition in (SEARCH_AGENT, LEADER_AGENT):
            row = await self.repository.get_by_slug(definition.slug)
            existing[row.slug] = {column.name: getattr(row, column.name) for column in Agent.__table__.columns}

        @asynccontextmanager
        async def session_context():
            yield self.db

        expected_slugs = {LEADER_AGENT.slug, *(definition.slug for definition in SUBAGENTS)}
        with patch.object(worker_lifespan.postgres_manager, "get_async_session_context", session_context):
            for _ in range(2):
                await worker_lifespan.ensure_agents_exist()
                self.db.session.expire_all()
                rows = self.db.session.execute(select(Agent)).scalars().all()
                self.assertEqual({row.slug for row in rows}, expected_slugs)
                self.assertEqual(len(rows), len(expected_slugs))
                for row in rows:
                    if row.slug in existing:
                        self.assertEqual(
                            {column.name: getattr(row, column.name) for column in Agent.__table__.columns},
                            existing[row.slug],
                        )
                for definition in SUBAGENTS:
                    if definition.slug in existing:
                        continue
                    row = await self.repository.get_by_slug(definition.slug)
                    self.assertEqual(row.backend_id, definition.backend_id)
                    self.assertEqual(row.name, definition.name)
                    self.assertEqual(row.description, definition.description)
                    self.assertEqual(row.agent_config, definition.context)
                    self.assertTrue(row.internal_only)
                    self.assertTrue(row.enabled)

    async def test_roles_share_class_and_create_new_instances_from_sql_configuration(self):
        first_record, first = await self.runtime(SEARCH_AGENT.slug)
        second_record, second = await self.runtime(CITATION_AGENT.slug)
        _, third = await self.runtime(SEARCH_AGENT.slug)
        self.assertIsInstance(first, SubAgentGraph)
        self.assertIs(type(first), type(second))
        self.assertIsNot(first, third)
        self.assertTrue(first_record.internal_only)
        self.assertTrue(second_record.internal_only)
        self.assertNotEqual(first_record.agent_config["system_prompt"], second_record.agent_config["system_prompt"])
        context = SubAgentContext.from_run(
            uid="user-1", run_id="run-1", thread_id="thread-1", request_id="request-1",
            model_spec="dashscope:qwen3.5-plus",
            defaults=first_record.agent_config,
        )
        context.system_prompt = "local mutation"
        fresh_record, _ = await self.runtime(SEARCH_AGENT.slug)
        self.assertEqual(fresh_record.agent_config, SEARCH_AGENT.context)

    async def test_public_list_and_delegation_only_include_enabled_roles(self):
        row = await self.repository.get_by_slug(CITATION_AGENT.slug)
        row.enabled = False
        self.db.session.flush()
        public = await self.repository.list_agents(public_only=True)
        self.assertEqual([item.slug for item in public], [LEADER_AGENT.slug])
        self.assertFalse(public[0].internal_only)
        for run_type in ("chat", "resume"):
            with patch.object(AgentRepository, "list_agents", side_effect=AssertionError("runtime loaded other agents")):
                _, leader = await self.runtime(LEADER_AGENT.slug, run_type)
            self.assertIsInstance(leader, LeaderAgent)
        self.assertEqual({a.slug for a in await self.repository.list_agents()}, {LEADER_AGENT.slug, SEARCH_AGENT.slug})
        row = await self.repository.get_by_slug(SEARCH_AGENT.slug)
        row.enabled = False
        self.db.session.flush()
        self.assertEqual([a.slug for a in await self.repository.list_agents()], [LEADER_AGENT.slug])

    async def test_runtime_uses_database_attributes_without_agent_library(self):
        custom = Agent(
            slug="database_only_agent", backend_id="SubAgentGraph", name="数据库子角色",
            description="数据库中的子角色描述",
            internal_only=True, enabled=True, agent_config={"system_prompt": "数据库中的 Prompt"},
        )
        self.db.session.add(custom)
        leader_record = await self.repository.get_by_slug(LEADER_AGENT.slug)
        leader_record.name = "数据库中的主角色"
        leader_record.description = "数据库中的主角色描述"
        self.db.session.flush()

        with patch.object(AgentLibrary, "__post_init__", side_effect=AssertionError("runtime used AgentLibrary")):
            current_record, leader = await self.runtime(LEADER_AGENT.slug, "chat")
            record, child = await self.runtime(custom.slug)
            self.assertEqual(current_record.name, leader_record.name)
            self.assertEqual(current_record.description, leader_record.description)
            self.assertIsInstance(leader, LeaderAgent)
            self.assertIn(custom.slug, [a.slug for a in await self.repository.list_agents()])
            self.assertIsInstance(child, SubAgentGraph)
            context = SubAgentContext.from_run(
                uid="user-1", run_id="child-1", thread_id="child-thread", request_id="request-1",
                model_spec="dashscope:qwen3.5-plus",
                defaults=record.agent_config,
            )
            self.assertEqual(context.system_prompt, "数据库中的 Prompt")

    async def test_context_preserves_defaults_without_sharing_nested_values(self):
        defaults = {"model_spec": "preset:model", "mcps": ["configured-server"], "tools": [["a"]]}
        values = dict(uid="user-1", run_id="run-1", thread_id="thread-1", request_id="request-1", defaults=defaults)
        first = SubAgentContext.from_run(**values, model_spec="first:model")
        second = SubAgentContext.from_run(**values, model_spec="chosen:model")
        first.mcps.append("local")
        first.tools[0].append("b")
        self.assertEqual(first.provider_id, "first")
        self.assertEqual(second.provider_id, "chosen")
        self.assertEqual(first.model, "model")
        self.assertEqual(second.model, "model")
        self.assertFalse(hasattr(second, "model_spec"))
        self.assertEqual(second.mcps, ["configured-server"])
        self.assertEqual(defaults["tools"], [["a"]])
        self.assertEqual(defaults["model_spec"], "preset:model")

    async def test_runtime_context_requires_explicit_model_and_trusted_run_identity(self):
        values = dict(uid="user-1", run_id="run-1", thread_id="thread-1", request_id="request-1")
        with self.assertRaises(TypeError):
            SubAgentContext.from_run(
                **values, defaults={"model_spec": "preset:model"}, created_by_run_id="parent-1",
            )
        with self.assertRaisesRegex(ValueError, "Run 身份"):
            SubAgentContext.from_run(**values, model_spec="run:model", defaults={"uid": "other"})
        with self.assertRaisesRegex(ValueError, "request_id"):
            SubAgentContext.from_run(**{**values, "request_id": ""}, model_spec="run:model")
        for invalid_model in ("provider", ":model", "provider:"):
            with self.subTest(invalid_model=invalid_model), self.assertRaisesRegex(ValueError, "provider_id:model_id"):
                SubAgentContext.from_run(**values, model_spec=invalid_model)
        context = SubAgentContext.from_run(
            **values,
            model_spec="configured:model",
            defaults={"model_spec": "preset:model"},
            created_by_run_id="parent-1",
        )
        self.assertEqual(context.provider_id, "configured")
        self.assertEqual(context.model, "model")
        self.assertIsInstance(context, SubAgentContext)
        self.assertEqual(context.uid, "user-1")
        self.assertEqual(context.created_by_run_id, "parent-1")

    async def test_context_uses_run_snapshot_without_agent_model_fallback(self):
        identity = dict(uid="user-1", run_id="run-1", thread_id="thread-1", request_id="request-1")
        context = SubAgentContext.from_run(
            **identity, model_spec="run:model:variant", defaults={"model_spec": "agent:default"},
        )
        self.assertEqual(context.provider_id, "run")
        self.assertEqual(context.model, "model:variant")
        self.assertFalse(hasattr(context, "model_spec"))

    async def test_new_agent_does_not_inject_default_model_or_mutate_definition(self):
        definition = AgentLibrary(
            slug="configured-agent", name="Configured", description="", backend_id="SubAgentGraph",
            context={"system_prompt": "Prompt"},
        )
        await self.repository.ensure_agent(definition=definition)
        context = BaseContext()
        row = await self.repository.get_by_slug(definition.slug)
        self.assertFalse(row.internal_only)
        self.assertNotIn("model", row.agent_config)
        self.assertEqual(context.model, "")
        self.assertNotIn("model", definition.context)

    async def test_unknown_backend_and_context_are_rejected_before_execution(self):
        row = await self.repository.get_by_slug(SEARCH_AGENT.slug)
        for config, error in (
            ({"unrecognized_field": True}, "未知 Agent Context"),
            ({"uid": "forged"}, "Run 身份"),
            ({"created_by_run_id": "forged"}, "Run 身份"),
            ([], "配置必须是字典"),
            ({"summary_threshold": float("nan")}, "JSON compliant"),
        ):
            with self.subTest(config=config):
                row.agent_config = config
                self.db.session.flush()
                with self.assertRaisesRegex(ValueError, error):
                    await self.runtime(row.slug)
        row.backend_id = "os.system"
        self.db.session.flush()
        with self.assertRaisesRegex(ValueError, "未知 Agent backend"):
            await self.runtime(row.slug)
        with self.assertRaisesRegex(ValueError, "Run 身份"):
            AgentLibrary(slug="bad", name="bad", description="", backend_id="SubAgentGraph", context={"uid": "forged"})

    async def test_public_specialist_and_delegated_generalist(self):
        row = await self.repository.get_by_slug(SEARCH_AGENT.slug)
        row.internal_only = False
        self.db.session.flush()
        _, specialist = await self.runtime(row.slug, "chat")
        _, generalist = await self.runtime(LEADER_AGENT.slug, "subagent")
        self.assertIsInstance(specialist, SubAgentGraph)
        self.assertIsInstance(generalist, LeaderAgent)

    async def test_common_graph_executes_each_role_with_its_own_prompt_and_checkpoint(self):
        calls = []

        class Model(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

            def _generate(self, messages, *args, **kwargs):
                calls.append(messages)
                return super()._generate(messages, *args, **kwargs)

        checkpointer, store = InMemorySaver(), InMemoryStore()
        model = Model(responses=[AIMessage(content="role result")])
        for definition in (SEARCH_AGENT, CITATION_AGENT):
            record, agent = await self.runtime(definition.slug)
            context = SubAgentContext(
                uid="user-1",
                thread_id=definition.slug,
                run_id=definition.slug,
                provider_id="dashscope",
                model="qwen3.5-plus",
            )
            context.update_context(record.agent_config)
            with (
                patch("backend.services.agent_service.buildin.subagents.subagent_graph.get_mcp_tools", AsyncMock(return_value=[])),
                patch("backend.services.agent_service.buildin.subagents.subagent_graph.load_chat_model", AsyncMock(return_value=model)) as load_model,
                patch.object(agent, "get_checkpointer", return_value=checkpointer),
                patch.object(agent, "get_store", return_value=store),
            ):
                graph = await agent.get_agent(context)
                config = {"configurable": {"thread_id": context.thread_id}}
                result = await graph.ainvoke({"messages": [HumanMessage(content="task")]}, config, context=context)
                snapshot = await graph.aget_state(config)
            self.assertEqual(result["messages"][-1].content, "role result")
            load_model.assert_awaited_once_with(provider_id=context.provider_id, model_id=context.model)
            self.assertEqual(snapshot.values["messages"][-1].content, "role result")
            self.assertIn(definition.context["system_prompt"], calls[-1][0].text)

    async def test_leader_loads_context_model_for_graph_and_summary(self):
        _, leader = await self.runtime(LEADER_AGENT.slug, "chat")
        model = object()
        module = "backend.services.agent_service.buildin.leader.agent"
        for model_id in ("first/model", "second/model"):
            context = LeaderAgentContext(provider_id="provider", model=model_id)
            with (
                patch(f"{module}.get_mcp_tools", AsyncMock(return_value=[])),
                patch(f"{module}.load_chat_model", AsyncMock(return_value=model)) as load_model,
                patch(f"{module}.create_agent") as create_agent,
                patch(f"{module}.create_composite_backend"),
                patch(f"{module}.create_custom_filesystem_middleware"),
                patch(f"{module}.create_summary_middleware_from_context") as summary,
                patch.object(leader, "get_checkpointer", return_value=None),
                patch.object(leader, "get_store", return_value=None),
            ):
                await leader.get_agent(context)
            load_model.assert_awaited_once_with(provider_id="provider", model_id=model_id)
            self.assertTrue(all(tool in create_agent.call_args.kwargs["tools"] for tool in COLLABORATION_TOOLS))
            self.assertIs(create_agent.call_args.kwargs["model"], model)
            self.assertTrue(any(isinstance(m, SkillMiddleware) for m in create_agent.call_args.kwargs["middleware"]))
            self.assertIs(summary.call_args.kwargs["model"], model)

    async def test_start_delegates_by_slug_without_waiting_using_runtime_identity(self):
        runtime = SimpleNamespace(context=BaseContext(uid="user-1", thread_id="thread", run_id="parent-1"), tool_call_id="call-1", state={})
        start = next(tool for tool in COLLABORATION_TOOLS if tool.name == "spawn_agent")
        with patch("backend.services.agent_service.collaboration.dispatch.CollaborationService.submit", autospec=True, return_value={"turn_id":"task"}) as submit:
            result = await start.coroutine(SEARCH_AGENT.slug, "调查资料", runtime)
        self.assertEqual(result["turn_id"], "task")
        self.assertEqual(submit.await_args.args[0].run_id, "parent-1")
        self.assertEqual(submit.await_args.kwargs, {"agent_slug": SEARCH_AGENT.slug, "description": "调查资料", "tool_call_id": "call-1"})

    async def test_spawn_rejects_parallel_ask_user_call(self):
        calls = [{"name": "ask_user"}, {"name": "spawn_agent"}]
        runtime = SimpleNamespace(state={"messages": [SimpleNamespace(tool_calls=calls)]})
        start = next(tool for tool in COLLABORATION_TOOLS if tool.name == "spawn_agent")
        with self.assertRaisesRegex(ToolException, "等待用户"):
            await start.coroutine(SEARCH_AGENT.slug, "调查资料", runtime)


class AgentSubagentMigrationTest(unittest.TestCase):
    def test_upgrade_backfills_roles_and_downgrade_preserves_existing_data(self):
        path = PROJECT_ROOT / "migrate/versions/0014_agent_is_subagent.py"
        spec = importlib.util.spec_from_file_location("agent_is_subagent_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE agent (id INTEGER PRIMARY KEY, slug TEXT NOT NULL, "
                "role TEXT NOT NULL, enabled BOOLEAN NOT NULL)"
            ))
            connection.execute(text(
                "INSERT INTO agent (id, slug, role, enabled) VALUES "
                "(1, 'LeaderAgent', 'orchestrator', 1), "
                "(2, 'search_agent', 'subagent', 1), "
                "(3, 'disabled_subagent', 'subagent', 0), "
                "(4, 'disabled_leader', 'orchestrator', 0)"
            ))
            original = connection.execute(text("SELECT id, slug, role, enabled FROM agent ORDER BY id")).all()
            with patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
                migration.upgrade()
                column = next(item for item in inspect(connection).get_columns("agent") if item["name"] == "is_subagent")
                self.assertFalse(column["nullable"])
                self.assertEqual(
                    connection.execute(text("SELECT id, is_subagent FROM agent ORDER BY id")).all(),
                    [(1, False), (2, True), (3, True), (4, False)],
                )
                connection.execute(text(
                    "INSERT INTO agent (id, slug, role, enabled) VALUES (5, 'new_leader', 'orchestrator', 1)"
                ))
                self.assertEqual(connection.execute(text("SELECT is_subagent FROM agent WHERE id = 5")).scalar_one(), False)
                with self.assertRaises(IntegrityError):
                    connection.execute(text(
                        "INSERT INTO agent (id, slug, role, enabled, is_subagent) "
                        "VALUES (6, 'invalid', 'orchestrator', 1, NULL)"
                    ))
                migration.downgrade()
                self.assertEqual(
                    {item["name"] for item in inspect(connection).get_columns("agent")},
                    {"id", "slug", "role", "enabled"},
                )
                self.assertEqual(
                    connection.execute(text("SELECT id, slug, role, enabled FROM agent WHERE id <= 4 ORDER BY id")).all(),
                    original,
                )


@asynccontextmanager
async def fake_session():
    yield object()


class AgentResultWaitTest(unittest.IsolatedAsyncioTestCase):
    async def test_wait_uses_sql_terminal_state_and_advances_event_cursor(self):
        repository = SimpleNamespace(
            get_user_run=AsyncMock(
                side_effect=[
                    SimpleNamespace(agent_status="running", error=None),
                    SimpleNamespace(agent_status="running", error=None),
                    SimpleNamespace(agent_status="completed", error=None),
                ]
            )
        )
        with (
            patch.object(agent_run_service, "session_context", fake_session),
            patch.object(agent_run_service, "AgentRunRepository", return_value=repository),
            patch.object(agent_run_service, "read_agent_run_events", AsyncMock(side_effect=[[("1-0", {})], [("2-0", {})]])) as events,
            patch.object(agent_run_service, "get_agent_run_result", AsyncMock(return_value="verified result")) as result,
        ):
            self.assertEqual(await agent_run_service.wait_agent_run_result("child-1", "user-1"), "verified result")
        self.assertEqual(events.await_args_list[1].kwargs["after_id"], "1-0")
        result.assert_awaited_once_with(current_uid="user-1", run_id="child-1")
        self.assertEqual(repository.get_user_run.await_args.kwargs["uid"], "user-1")

    async def test_failure_timeout_and_cancellation_do_not_become_completed(self):
        repository = SimpleNamespace(get_user_run=AsyncMock(return_value=SimpleNamespace(agent_status="failed", error="failed task")))
        with (
            patch.object(agent_run_service, "session_context", fake_session),
            patch.object(agent_run_service, "AgentRunRepository", return_value=repository),
            patch.object(agent_run_service, "read_agent_run_events", AsyncMock(side_effect=asyncio.CancelledError)),
        ):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                await agent_run_service.wait_agent_run_result("child-1", "user-1")
            repository.get_user_run.return_value = SimpleNamespace(agent_status="running", error=None)
            with self.assertRaises(AgentRunTimeOut):
                await agent_run_service.wait_agent_run_result("child-1", "user-1", time_out=0)
            with self.assertRaises(asyncio.CancelledError):
                await agent_run_service.wait_agent_run_result("child-1", "user-1")


if __name__ == "__main__":
    unittest.main()
