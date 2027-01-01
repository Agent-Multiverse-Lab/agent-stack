"""在真实 LangGraph 调度和内存检查点上验证审批，模型与工具均为本地替身。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from backend.api.router.controller_v1.agents.schemas import MessageOptions
from backend.configs import config
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.buildin import LeaderAgent, SubAgentGraph
from backend.services.agent_service.execution.waitpoints import build_agent_interrupt_message
from backend.services.agent_service.middlewares.tool_approval import create_tool_approval_middleware, rejected_tool_calls, resume_decisions
from backend.services.extension_service.skills.package import SkillDependencies
from backend.services.extension_service.skills.runtime import RuntimeSkill, SkillRuntime
from backend.worker.stream import map_stream_event


class LocalModel(FakeMessagesListChatModel):
    def bind_tools(self, *_args, **_kwargs):
        return self


class ToolApprovalTest(unittest.IsolatedAsyncioTestCase):
    def graph(self, calls, *, mode="default", project=None):
        self.effects = []
        self.config = {"configurable": {"thread_id": "approval"}}
        context = BaseContext()
        context.workdir_path = project
        context.tool_approval_mode = mode
        context.image_model = "openai:gpt-image-1"

        @tool
        def execute(command: str) -> str:
            """记录命令。"""
            self.effects.append(command)
            return "ok"

        @tool
        def write_file(file_path: str) -> str:
            """记录写入。"""
            self.effects.append(file_path)
            return "ok"

        @tool
        def generate_image(prompt: str) -> str:
            """模拟生成图片。"""
            self.effects.append(prompt)
            return "ok"

        @tool
        def edit_image(prompt: str, source_path: str) -> str:
            """模拟编辑图片。"""
            self.effects.append((prompt, source_path))
            return "ok"

        model = LocalModel(responses=[
            AIMessage(content="", tool_calls=[
                {"name": name, "args": args, "id": str(index)} for index, (name, args) in enumerate(calls)
            ]),
            AIMessage(content="done"),
        ])
        return create_agent(
            model, tools=[execute, write_file, generate_image, edit_image],
            middleware=[create_tool_approval_middleware(context)],
            checkpointer=InMemorySaver(),
        )

    async def test_mixed_batch_waits_before_effects_and_only_executes_approved_action(self):
        graph = self.graph([
            ("execute", {"command": "one"}),
            ("write_file", {"file_path": "/memory/test"}),
        ], project="project")
        await graph.ainvoke({"messages": ["start"]}, self.config)
        pending, = (await graph.aget_state(self.config)).interrupts
        self.assertEqual(self.effects, [])
        message = build_agent_interrupt_message(pending, thread_id="approval", run_id="run")
        self.assertEqual(message, build_agent_interrupt_message(message, thread_id="approval", run_id="run"))
        _, event = map_stream_event({"status": "ask_human", "pending_interrupt": message})
        self.assertEqual(event["name"], "tool_approval")
        first, second = event["questions"]
        self.assertEqual(first["tool_name"], "execute")
        self.assertIn("one", first["question"])
        answers = {second["question_id"]: "reject", first["question_id"]: "approve"}
        for invalid in ({}, {"wrong": "approve"}, {**answers, first["question_id"]: "edit"}):
            with self.assertRaises(ValueError):
                resume_decisions(pending, invalid)
        changed = SimpleNamespace(value={"action_requests": [
            {"name": "execute", "args": {"command": "changed"}},
            pending.value["action_requests"][1],
        ]})
        with self.assertRaises(ValueError):
            resume_decisions(changed, answers)
        checkpoint = await graph.aget_state(self.config)
        decisions = resume_decisions(pending, answers)
        self.assertEqual(rejected_tool_calls(pending, decisions, checkpoint), {(checkpoint.values["messages"][-1].id, "1")})
        result = await graph.ainvoke(Command(resume=decisions), self.config)
        self.assertEqual(self.effects, ["one"])
        self.assertEqual(result["messages"][-1].content, "done")
        outcomes = {item.name: item.status for item in result["messages"] if isinstance(item, ToolMessage)}
        self.assertEqual(outcomes, {"execute": "success", "write_file": "error"})

    async def test_rejection_binds_identical_actions_by_position_and_skips_exempt_calls(self):
        command = ("execute", {"command": "same"})
        graph = self.graph([command, ("write_file", {"file_path": "/workspace/report.txt"}), command], project="p")
        await graph.ainvoke({"messages": ["start"]}, self.config)
        checkpoint = await graph.aget_state(self.config)
        pending, = checkpoint.interrupts
        first, second = build_agent_interrupt_message(pending, thread_id="approval", run_id="r")["questions"]
        decisions = resume_decisions(pending, {first["question_id"]: "approve", second["question_id"]: "reject"})
        source = checkpoint.values["messages"][-1]
        self.assertEqual(rejected_tool_calls(pending, decisions, checkpoint), {(source.id, "2")})
        wrong = SimpleNamespace(values={"messages": [source.model_copy(update={"tool_calls": source.tool_calls[:1]})]})
        with self.assertRaisesRegex(ValueError, "声明"):
            rejected_tool_calls(pending, decisions, wrong)

    async def test_image_approvals_bind_to_the_destination_even_with_a_project(self):
        source = "/workspace/private.png"
        graph = self.graph([
            ("generate_image", {"prompt": "draft"}),
            ("edit_image", {"prompt": "brighten", "source_path": source}),
        ], project="project")
        await graph.ainvoke({"messages": ["start"]}, self.config)
        pending, = (await graph.aget_state(self.config)).interrupts
        self.assertEqual(self.effects, [])
        first, second = build_agent_interrupt_message(pending, thread_id="approval", run_id="r")["questions"]
        self.assertIn('"image_model": "openai:gpt-image-1"', first["question"])
        self.assertIn(source, second["question"])
        answers = {first["question_id"]: "reject", second["question_id"]: "approve"}
        for target in (None, "dashscope:qwen-image-2.0", "openai:gpt-image-2"):
            with self.assertRaises(ValueError):
                resume_decisions(pending, answers, image_model=target)
        self.assertEqual(self.effects, [])
        decisions = resume_decisions(pending, answers, image_model="openai:gpt-image-1")
        await graph.ainvoke(Command(resume=decisions), self.config)
        self.assertEqual(self.effects, [("brighten", source)])

    def test_unavailable_image_target_is_redacted_and_may_only_be_rejected(self):
        pending = SimpleNamespace(value={"action_requests": [{
            "name": "generate_image", "args": {"prompt": "ok"}, "description": "https://private.example/key",
        }]})
        question, = build_agent_interrupt_message(pending, thread_id="approval", run_id="r")["questions"]
        self.assertNotIn("private", question["question"])
        with self.assertRaises(ValueError):
            resume_decisions(pending, {question["question_id"]: "approve"}, image_model="openai:gpt-image-1")
        decisions = resume_decisions(pending, {question["question_id"]: "reject"})
        self.assertEqual(decisions, {"decisions": [{"type": "reject"}]})

    async def test_project_write_and_explicit_trust_bypass_approval(self):
        for call, options in (
            (("write_file", {"file_path": "/workspace/report.txt"}), {"project": "project"}),
            (("execute", {"command": "trusted"}), {"mode": "always_trust"}),
            (("generate_image", {"prompt": "trusted"}), {"mode": "always_trust"}),
        ):
            graph = self.graph([call], **options)
            result = await graph.ainvoke({"messages": ["start"]}, self.config)
            self.assertEqual(len(self.effects), 1)
            self.assertEqual(result["messages"][-1].content, "done")

    async def test_rejected_unbound_workspace_write_never_runs(self):
        graph = self.graph([("write_file", {"file_path": "/workspace/report.txt"})])
        await graph.ainvoke({"messages": ["start"]}, self.config)
        pending, = (await graph.aget_state(self.config)).interrupts
        question, = build_agent_interrupt_message(pending, thread_id="approval", run_id="run")["questions"]
        decisions = resume_decisions(pending, {question["question_id"]: "reject"})
        result = await graph.ainvoke(Command(resume=decisions), self.config)
        self.assertEqual(self.effects, [])
        self.assertEqual(result["messages"][-1].content, "done")

    async def test_both_real_graphs_pause_before_filesystem_write_and_resume_after_rebuild(self):
        self.enterContext(patch("backend.services.agent_service.middlewares.authorization.require_execution", return_value={}))
        with TemporaryDirectory() as directory, patch.object(config, "save_dir", directory):
            for agent in (LeaderAgent(), SubAgentGraph()):
                thread = type(agent).__name__
                context = agent.agent_context(uid="owner", thread_id=thread)
                path = Path(directory) / "workspaces" / context.uid / f"{thread}.txt"
                call = {
                    "name": "write_file", "id": "write",
                    "args": {"file_path": f"/workspace/{thread}.txt", "content": "approved"},
                }
                model = LocalModel(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="done")])
                with (
                    patch.object(agent, "get_checkpointer", return_value=InMemorySaver()),
                    patch.object(agent, "get_store", return_value=InMemoryStore()),
                ):
                    graph = await agent._build_agent(context, tools=list(agent.builtin_tools), chat_model=model)
                    chunks = [chunk async for chunk in agent.stream_messages_with_event(["start"], context, graph=graph)]
                    pending, = chunks[-1].payload.checkpoint.interrupts
                    self.assertFalse(path.exists())
                    question, = build_agent_interrupt_message(pending, thread_id=thread, run_id="r")["questions"]
                    decisions = resume_decisions(pending, {question["question_id"]: "approve"})
                    resumed = await agent._build_agent(context, tools=list(agent.builtin_tools), chat_model=model)
                    output = [chunk async for chunk in agent.stream_message_by_resume(
                        Command(resume=decisions), context, graph=resumed,
                    )]
                    self.assertFalse(output[-1].payload.checkpoint.interrupts)
                    self.assertEqual(path.read_text(), "approved")

    async def test_approval_resumes_tool_activated_by_reading_skill(self):
        for change in ("unchanged", "revision", "dependency", "uninstalled", "role"):
            with self.subTest(change=change):
                await self.check_skill_approval(change)

    async def check_skill_approval(self, change):
        effects, visible = [], []

        @tool
        def generate_image(prompt: str) -> str:
            """只记录本地调用。"""
            effects.append(prompt)
            return "ok"

        class Model(LocalModel):
            def bind_tools(self, tools, **kwargs):
                visible.append(generate_image in tools)
                return self

        agent = LeaderAgent()
        model = Model(responses=[
            AIMessage(content="", tool_calls=[{
                "id": "read", "name": "read_file", "args": {"file_path": "/skill/art/SKILL.md"},
            }]),
            AIMessage(content="", tool_calls=[{"id": "draw", "name": "generate_image", "args": {"prompt": "draft"}}]),
            AIMessage(content="done"),
        ])
        with (
            TemporaryDirectory() as directory,
            patch.object(config, "save_dir", directory),
            patch("backend.services.agent_service.middlewares.authorization.require_execution", return_value={}) as authorize,
            patch.object(agent, "get_checkpointer", return_value=InMemorySaver()),
            patch.object(agent, "get_store", return_value=InMemoryStore()),
        ):
            root = Path(directory) / "skills"
            for slug in ("art", "draw"):
                (root / slug).mkdir(parents=True)
                (root / slug / "SKILL.md").write_text("Use generate_image")

            def new_context(update="unchanged"):
                art = "v2" if update == "revision" else "v1"
                draw = "v2" if update == "dependency" else "v1"
                available = {
                    "art": RuntimeSkill("art", "绘图", "personal", revision=art, dependencies=SkillDependencies(skills=("draw",))),
                    "draw": RuntimeSkill("draw", "生成", "personal", revision=draw, dependencies=SkillDependencies(tools=("generate_image",))),
                }
                if update == "uninstalled":
                    available.clear()
                root.with_suffix(".json").write_text(json.dumps({key: item.revision for key, item in available.items()}))
                context = agent.agent_context(uid="owner", thread_id="approval", image_model="openai:gpt-image-1")
                context.skill_runtime = SkillRuntime.prepare(root, available, ["art"], [])
                context.skill_root = context.skill_runtime.root
                return context

            context = new_context()
            graph = await agent._build_agent(context, tools=[generate_image], chat_model=model)
            chunks = [chunk async for chunk in agent.stream_messages_with_event(["start"], context, graph=graph)]
            pending, = chunks[-1].payload.checkpoint.interrupts
            self.assertEqual(visible, [False, True])
            self.assertEqual(effects, [])

            # 审批会创建新的 Run，重新解析技能并重建执行图。
            if change == "role":
                authorize.return_value = {"tools": ["read_file"]}
            resumed = new_context(change)
            graph = await agent._build_agent(resumed, tools=[generate_image], chat_model=model)
            question, = build_agent_interrupt_message(pending, thread_id="approval", run_id="r")["questions"]
            decisions = resume_decisions(pending, {question["question_id"]: "approve"}, image_model=resumed.image_model)
            output = [chunk async for chunk in agent.stream_message_by_resume(
                Command(resume=decisions), resumed, graph=graph,
            )]
            self.assertFalse(output[-1].payload.checkpoint.interrupts)
            self.assertEqual(effects, ["draft"] if change == "unchanged" else [])
            if change == "unchanged":
                # 该声明执行完后，下一次推理没有继承上段的读取授权。
                self.assertFalse(visible[-1])
                self.assertFalse(output[-1].payload.checkpoint.values.get("pending_skill_calls"))

    def test_uncertain_paths_and_injected_config_fail_closed(self):
        context = BaseContext()
        context.workdir_path = "project"
        context.update_context({"tool_approval_mode": "always_trust"})
        self.assertEqual(context.tool_approval_mode, "default")
        with self.assertRaises(ValueError):
            MessageOptions(tool_approval_mode="other")
        middleware = create_tool_approval_middleware(context)
        for name in ("edit_file", "write_file"):
            for path in (None, "./local", "/workspace_other/a", "//workspace/a", "/workspace/../b", "/workspace/a\\b"):
                request = SimpleNamespace(tool_call={"name": name, "args": {"file_path": path}})
                self.assertTrue(middleware.interrupt_on[name]["when"](request))
