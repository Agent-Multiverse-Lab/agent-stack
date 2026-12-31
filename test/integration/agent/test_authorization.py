"""持久身份、资源授权和工具调用均在实际调用时复核。"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from sqlalchemy import select

from backend.infrastructure.database.models import Agent, AgentRun, AgentRunExecution, AgentSession, ApiApplication, AppEndUser, User
from backend.services.agent_service.buildin.leader.context import LeaderAgentContext
from backend.services.agent_service.buildin.subagents import SubAgentContext, SubAgentGraph
from backend.services.agent_service.middlewares import authorization
from backend.services.agent_service.middlewares.authorization import AuthorizationMiddleware, ExecutionRevoked, require_execution
from backend.services.agent_service.middlewares.model_retry_middleware import create_model_retry_middleware
from backend.services.agent_service.middlewares.summary_middleware import create_summary_middleware_from_context
from backend.services.extension_service.skills.package import SkillDependencies
from backend.services.extension_service.skills.runtime import RuntimeSkill, SkillRuntime
from test.support.sqlite import SQLiteChatTestCase


class AuthorizationTest(SQLiteChatTestCase):
    def setUp(self):
        super().setUp()

        @asynccontextmanager
        async def database():
            yield self.db

        self.enterContext(patch.object(authorization, "session_context", database))
        self.agent = self.session.scalar(select(Agent))
        self.agent.backend_id = "LeaderAgent"
        self.user = self.session.get(User, 1)
        self.context = LeaderAgentContext(uid="user-1", thread_id="t", run_id="r", request_id="i")
        self.context.agent_slug = "leader"
        self.context.worker_id = "worker"
        lease = datetime.now(UTC) + timedelta(minutes=5)
        self.thread = AgentSession(id=1, uid="user-1", thread_id="t", agent_id="leader", title="test")
        self.session.add(self.thread)
        self.session.flush()
        self.run = AgentRun(
            id="r", uid="user-1", thread_id="t", request_id="i", agent_session_id=1, agent_id="leader",
            worker_id="worker", agent_status="running", lease_expires_at=lease,
        )
        self.session.add(self.run)
        self.session.flush()
        self.execution = AgentRunExecution(
            id="e", run_id="r", worker_id="worker", status="running", execution_no=1, lease_expires_at=lease,
        )
        self.session.add(self.execution)
        self.session.commit()
        self.runtime = SimpleNamespace(context=self.context)
        self.handler = AsyncMock(return_value="executed")

    def tool_call(self, tool, **args):
        return SimpleNamespace(
            tool=tool, runtime=self.runtime, state={},
            tool_call={"id": "call", "name": tool.name, "args": args},
        )

    async def test_revocation_between_model_and_tool_stops_execution(self):
        tool = SimpleNamespace(name="calculator")
        middleware = AuthorizationMiddleware([tool], [])
        request = self.tool_call(tool)
        self.assertEqual(await middleware.awrap_tool_call(request, self.handler), "executed")
        self.handler.reset_mock()
        expired = datetime.now(UTC) - timedelta(seconds=1)
        for subject, key, value in (
            (self.user, "is_active", False), (self.agent, "enabled", False), (self.agent, "internal_only", True),
            (self.agent, "backend_id", "SubAgentGraph"), (self.thread, "uid", "user-2"),
            (self.thread, "agent_id", "other"), (self.thread, "workdir_path", "other"),
            (self.thread, "deleted_at", expired), (self.thread, "cooperation_stopped", True),
            (self.run, "agent_status", "cancel_requested"), (self.run, "request_id", "other"),
            (self.run, "lease_expires_at", expired), (self.execution, "lease_expires_at", expired),
            (self.execution, "worker_id", "replacement"), (self.execution, "finished_at", expired),
        ):
            with self.subTest(subject=type(subject).__name__, key=key):
                original = getattr(subject, key)
                setattr(subject, key, value)
                self.session.commit()
                with self.assertRaises(ExecutionRevoked):
                    await middleware.awrap_tool_call(request, self.handler)
                setattr(subject, key, original)
                self.session.commit()
        self.handler.assert_not_awaited()

    async def test_app_identity_requires_enabled_membership_and_active_owner(self):
        for row in (ApiApplication, AppEndUser):
            row.__table__.create(self.session.get_bind())
        self.user.is_active, self.user.is_app_user = False, True
        app = ApiApplication(id="app", owner_uid="user-2", name="External", agent_id="leader", model_spec="test:initial")
        self.session.add(app)
        self.session.flush()
        member = AppEndUser(app_id="app", uid=self.user.uid, external_id="test")
        self.session.add(member)
        self.session.commit()
        self.assertEqual(await require_execution(self.context), {})
        for row, field in ((member, "enabled"), (app, "enabled"), (self.session.get(User, 2), "is_active")):
            setattr(row, field, False)
            self.session.commit()
            with self.assertRaises(ExecutionRevoked):
                await require_execution(self.context)
            setattr(row, field, True)

    async def test_model_and_summary_recheck_permissions_without_retry(self):
        middleware = AuthorizationMiddleware([], [])
        request = SimpleNamespace(runtime=self.runtime, state={}, tools=[], override=SimpleNamespace)
        await middleware.awrap_model_call(request, self.handler)
        self.user.is_active = False
        self.session.commit()
        with self.assertRaises(ExecutionRevoked):
            await middleware.aafter_model({}, self.runtime)
        retry = create_model_retry_middleware(max_retries=2)
        wrapped = AsyncMock(side_effect=ExecutionRevoked())
        with self.assertRaises(ExecutionRevoked):
            await retry.awrap_model_call(request, wrapped)
        wrapped.assert_awaited_once()
        model = FakeMessagesListChatModel(responses=[AIMessage(content="none")])
        summary = create_summary_middleware_from_context(self.context, backend=None, model=model)
        with patch.object(type(model), "ainvoke", new_callable=AsyncMock) as invoke:
            for method in (summary._acreate_summary, summary._acreate_summary_or_raise):
                with self.assertRaises(ExecutionRevoked):
                    await method([HumanMessage(content="private")])
            invoke.assert_not_awaited()

    async def test_filtering_cannot_be_bypassed_by_direct_or_nested_tool_call(self):
        first, second = SimpleNamespace(name="calculator"), SimpleNamespace(name="web_fetch")
        mcp = SimpleNamespace(name="vision_scan", metadata={"mcp_server": "vision"})
        image = SimpleNamespace(name="call_image_mcp")
        tools = [first, second, mcp, image]
        self.context.tools = ["calculator", "call_image_mcp"]
        self.context.mcps = ["vision"]
        self.agent.agent_config = {"tools": ["web_fetch", "call_image_mcp"], "mcps": ["vision"]}
        self.session.commit()
        discover = self.enterContext(patch.object(authorization, "get_mcp_tools", return_value=[mcp]))
        middleware = AuthorizationMiddleware(tools, [])
        request = SimpleNamespace(runtime=self.runtime, state={}, tools=tools, override=SimpleNamespace)
        await middleware.awrap_model_call(request, self.handler)
        self.assertEqual(self.handler.await_args.args[0].tools, [mcp, image])
        self.handler.reset_mock()
        for candidate in (first, second, SimpleNamespace(name=mcp.name), SimpleNamespace(name="unknown")):
            result = await middleware.awrap_tool_call(self.tool_call(candidate), self.handler)
            self.assertEqual(result.status, "error")
        discover.return_value = [SimpleNamespace(name=mcp.name, metadata={"mcp_server": "other"})]
        self.assertEqual((await middleware.awrap_tool_call(self.tool_call(mcp), self.handler)).status, "error")
        discover.return_value = [mcp]
        self.agent.agent_config = {"mcps": ["other"]}
        self.session.commit()
        for call in (self.tool_call(mcp), self.tool_call(image, tool_name=mcp.name)):
            self.assertEqual((await middleware.awrap_tool_call(call, self.handler)).status, "error")
        self.handler.assert_not_awaited()

    def math_skills(self):
        root = self.root / "skills"
        (root / "math").mkdir(parents=True)
        (root / "math" / "SKILL.md").write_text("Use the calculator")
        root.with_suffix(".json").write_text('{"math":"v1"}')
        skill = RuntimeSkill("math", "数学", "personal", revision="v1", dependencies=SkillDependencies(tools=("calculator",)))
        return SkillRuntime.prepare(root, {"math": skill}, ["math"], [])

    async def test_only_authorized_skill_paths_can_be_read(self):
        self.context.skill_runtime = self.math_skills()
        read = SimpleNamespace(name="read_file")
        middleware = AuthorizationMiddleware([], [SimpleNamespace(tools=[read])])
        for path in ("/skill/revoked/SKILL.md", "/skill/math/../revoked/SKILL.md"):
            result = await middleware.awrap_tool_call(self.tool_call(read, file_path=path), self.handler)
            self.assertEqual(result.status, "error")
        self.handler.assert_not_awaited()

    async def test_graph_checks_skill_activation_and_revocation_after_model_decision(self):
        visible, policy = [], {}

        @tool
        async def calculator(a: int, b: int) -> str:
            """计算两个整数的和。"""
            return await self.handler(a, b)

        class Model(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                visible.append(calculator in tools)
                return self

            def _generate(self, messages, *args, **kwargs):
                result = super()._generate(messages, *args, **kwargs)
                if len(visible) == 4:
                    policy["tools"] = ["other"]
                return result

        def calculate(key):
            return AIMessage(content="", tool_calls=[{"id": key, "name": "calculator", "args": {"a": 1, "b": 2}}])

        read = {"id": "manifest", "name": "read_file", "args": {"file_path": "/skill/math/SKILL.md"}}
        model = Model(responses=[
            calculate("before"), AIMessage(content="", tool_calls=[read]), calculate("after"), calculate("revoked"), AIMessage(content="done"),
        ])
        agent, context = SubAgentGraph(), SubAgentContext(uid="user-1", thread_id="t")
        context.skill_runtime = self.math_skills()
        context.skill_root = context.skill_runtime.root
        with (
            patch.object(authorization, "require_execution", return_value=policy),
            patch.object(agent, "get_checkpointer", return_value=None),
            patch.object(agent, "get_store", return_value=None),
        ):
            graph = await agent._build_agent(context, tools=[calculator], chat_model=model)
            result = await graph.ainvoke({"messages": [HumanMessage(content="test")]}, context=context)
        self.assertEqual(visible, [False, False, True, True, False])
        self.assertEqual(
            [(m.tool_call_id, m.status) for m in result["messages"] if isinstance(m, ToolMessage)],
            [("before", "error"), ("manifest", "success"), ("after", "success"), ("revoked", "error")],
        )
        self.handler.assert_awaited_once_with(1, 2)
