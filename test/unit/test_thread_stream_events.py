import asyncio
import json
import unittest
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from langchain.messages import HumanMessage
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langgraph.types import Command, StateSnapshot

from backend.agents.base_agent import AgentStreamEnd
from backend.agents.base_context import BaseContext
from backend.agents.buildin.subagents import SubAgentContext
from backend.agents.services import session_service as thread_service


async def no_interrupt(**kwargs):
    return
    yield


@asynccontextmanager
async def fake_session():
    yield object()


def raw_event(method, data):
    return {"method": method, "params": {"data": data}}


class FakeAgent:
    agent_context = BaseContext

    def __init__(self, events=(), error: Exception | None = None) -> None:
        self.events = events
        self.error = error
        self.final_snapshot = StateSnapshot(
            values={}, next=(), config={}, metadata=None, created_at=None,
            parent_config=None, tasks=(), interrupts=(),
        )

    async def stream_messages_with_event(self, *_args, **_kwargs):
        self.runtime_context = _kwargs["runtime_context"]
        if self.error is not None:
            raise self.error
        for event in self.events:
            yield event
        yield AgentStreamEnd("agent_checkpoint", self.final_snapshot)

    async def stream_message_by_resume(self, resume_input, **_kwargs):
        self.resume_input = resume_input
        self.runtime_context = _kwargs["runtime_context"]
        if self.error is not None:
            raise self.error
        for event in self.events:
            yield event
        yield AgentStreamEnd("agent_checkpoint", self.final_snapshot)

    async def get_agent(self, context):
        return SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(tasks=(SimpleNamespace(interrupts=(object(),)),))))


@contextmanager
def use_agent(agent, *, slug="test-agent", agent_session_metadata=None):
    """替换仓储和执行实例，保留实际的会话绑定和运行上下文构造。"""
    agent_session = SimpleNamespace(project_id="project-1", agent_id=slug, agent_session_metadata=agent_session_metadata or {})
    agent_sessions = SimpleNamespace(
        get_agent_session_by_thread_id_for_user=AsyncMock(return_value=agent_session),
    )
    record = SimpleNamespace(
        slug=slug, name="测试角色", backend_id="LeaderAgent", role="orchestrator",
        is_subagent=False, agent_config={"model_spec": "preset:model"},
    )
    agents = SimpleNamespace(get_by_slug_for_run_type=AsyncMock(return_value=record))
    with (
        patch.object(thread_service, "AgentSessionRepository", return_value=agent_sessions),
        patch.object(thread_service, "AgentRepository", return_value=agents),
        patch.object(thread_service.agent, "get_agent_class", return_value=Mock(
            agent_context=agent.agent_context, return_value=agent,
        )),
    ):
        yield


class ThreadStreamEventTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(thread_service, "session_files", AsyncMock(return_value=SimpleNamespace(workdir="demo"))))
        self.enterContext(patch.object(thread_service.SkillService, "prepare_for_run", AsyncMock(return_value="/skills/run")))
        # 本组验证流协议；持久化和审计 SQL 由独立测试验证。
        for current in (
            patch.object(thread_service, "_build_model_message_audit_collector", return_value=None),
            patch.object(thread_service, "save_message_from_langgraph_state", AsyncMock(return_value=None)),
        ):
            current.start()
            self.addCleanup(current.stop)

    async def test_build_agent_runtime_looks_up_uuid_thread_for_user(self):
        thread_id = "b2308e62-68a3-433e-b051-7e0c218a9249"
        agent_session = SimpleNamespace(project_id="project-1", uid="user-1", agent_id="test-agent")
        agent_session_repository = SimpleNamespace(
            get_agent_session_by_thread_id_for_user=AsyncMock(return_value=agent_session),
        )
        agent_item = SimpleNamespace(
            slug="test-agent",
            backend_id="SubAgentGraph",
            name="测试角色",
            description="test",
            agent_config={},
        )
        agent_repository = SimpleNamespace(get_by_slug_for_run_type=AsyncMock(return_value=agent_item))
        agent_instance = object()
        db = object()

        with (
            patch(
                "backend.agents.services.session_service.AgentSessionRepository",
                return_value=agent_session_repository,
            ),
            patch(
                "backend.agents.services.session_service.AgentRepository",
                return_value=agent_repository,
            ),
            patch.object(
                thread_service.agent,
                "get_agent_class",
                return_value=Mock(agent_context=SubAgentContext, return_value=agent_instance),
            ) as resolve_class,
        ):
            result = await thread_service._build_agent_runtime(
                agent_slug="test-agent",
                user=SimpleNamespace(uid="user-1"),
                thread_id=thread_id,
                db=db,
                run_id="run-1", request_id="request-1",
                run_type="subagent", created_by_run_id="parent-run",
                model_spec="dashscope:qwen3.8-max",
            )

        self.assertEqual((agent_session, agent_item, agent_instance), result[:3])
        context = result[3]
        self.assertIsInstance(context, SubAgentContext)
        self.assertEqual(context.created_by_run_id, "parent-run")
        self.assertEqual((context.provider_id, context.model), ("dashscope", "qwen3.8-max"))
        resolve_class.assert_called_once_with(agent_item.backend_id)
        resolve_class.return_value.assert_called_once_with()
        agent_session_repository.get_agent_session_by_thread_id_for_user.assert_awaited_once_with(
            thread_id=thread_id,
            user_id="user-1",
        )

    async def test_resume_uses_owned_thread_agent_and_rejects_a_different_slug(self):
        agent_session = SimpleNamespace(project_id="project-1", agent_id="custom-leader")
        agent_sessions = SimpleNamespace(get_agent_session_by_thread_id_for_user=AsyncMock(return_value=agent_session))
        agent_item = SimpleNamespace(
            slug="custom-leader", name="自定义角色", backend_id="LeaderAgent",
            agent_config={},
        )
        agents = SimpleNamespace(get_by_slug_for_run_type=AsyncMock(return_value=agent_item))
        runtime_args = dict(
            user=SimpleNamespace(uid="user-1"), thread_id="thread-1", db=object(),
            run_type="resume", model_spec="test:model", run_id="run-1", request_id="request-1",
        )
        with (
            patch.object(thread_service, "AgentSessionRepository", return_value=agent_sessions),
            patch.object(thread_service, "AgentRepository", return_value=agents),
        ):
            bound_thread, bound_agent, _, _ = await thread_service._build_agent_runtime(
                agent_slug=None, **runtime_args,
            )
            self.assertIs(bound_thread, agent_session)
            self.assertIs(bound_agent, agent_item)
            agent_sessions.get_agent_session_by_thread_id_for_user.assert_awaited_once_with(user_id="user-1", thread_id="thread-1")
            with self.assertRaisesRegex(ValueError, "未绑定智能体"):
                await thread_service._build_agent_runtime(agent_slug="other", **runtime_args)
        agents.get_by_slug_for_run_type.assert_awaited_once_with(slug="custom-leader", run_type="resume")

    async def test_runtime_context_includes_selected_model(self):
        context = BaseContext.from_run(
            uid="user-1",
            run_id="run-1",
            thread_id="thread-1",
            request_id="request-1",
            model_spec="dashscope:qwen3.8-max",
        )

        self.assertEqual("dashscope", context.provider_id)
        self.assertEqual("qwen3.8-max", context.model)

    async def collect_events(
        self, agent: FakeAgent, *, agent_session_metadata=None,
        model_spec="dashscope:qwen3.8-max", interrupt_handler=no_interrupt,
    ) -> list[dict]:
        input_message = SimpleNamespace(
            content="hello",
            image_content=None,
            msg_type="text",
            msg_metadata={"attachment_file_ids": []},
            langchain_msg=HumanMessage(content="hello"),
        )
        current_user = SimpleNamespace(uid="user-1")
        save_messages = AsyncMock(return_value=None)
        self.save_messages = save_messages
        self.save_partial = AsyncMock()

        with (
            use_agent(agent, agent_session_metadata=agent_session_metadata),
            patch(
                "backend.agents.services.session_service.save_message_from_langgraph_state",
                new=save_messages,
            ),
            patch(
                "backend.agents.services.session_service.check_agent_interrupt_handler",
                new=interrupt_handler,
            ),
            patch.object(thread_service.postgres_manager, "get_async_session_context", fake_session),
            patch.object(thread_service, "save_partial_message", self.save_partial),
            patch.object(thread_service, "_persist_agent_state", AsyncMock()) as persist,
        ):
            self.persist_state = persist
            return [
                json.loads(chunk)
                async for chunk in thread_service.stream_agent_response(
                    agent_slug="test-agent",
                    thread_id="thread-1",
                    runtime_metadata={
                        "model_spec": model_spec,
                        "run_id": "run-1",
                        "request_id": "request-1",
                        "thread_id": "thread-1",
                        "worker_id": "worker-1",
                    },
                    thread_input_message=input_message,
                    current_user=current_user,
                    db=object(),
                )
            ]

    async def test_stream_error_saves_partial_message(self) -> None:
        class PartialAgent(FakeAgent):

            async def stream_messages_with_event(self, *_args, **_kwargs):
                yield raw_event(
                    "messages",
                    (
                        {
                            "event": "content-block-delta",
                            "index": 0,
                            "delta": {"type": "text-delta", "text": "半句"},
                        },
                        {"run_id": "model-run-1"},
                    ),
                )
                raise RuntimeError("stream boom")

        with (
            use_agent(PartialAgent()),
            patch.object(thread_service, "check_agent_interrupt_handler", new=no_interrupt),
            patch.object(thread_service.postgres_manager, "get_async_session_context", fake_session),
            patch.object(thread_service, "save_partial_message", AsyncMock()) as partial,
        ):
            events = [
                json.loads(chunk)
                async for chunk in thread_service.stream_agent_response(
                    agent_slug="test-agent",
                    thread_id="thread-1",
                    runtime_metadata={
                        "model_spec": "dashscope:qwen3.8-max",
                        "run_id": "run-1",
                        "request_id": "request-1",
                        "thread_id": "thread-1",
                        "worker_id": "worker-1",
                    },
                    thread_input_message=SimpleNamespace(
                        content="hello",
                        image_content=None,
                        msg_type="text",
                        msg_metadata={"attachment_file_ids": []},
                        langchain_msg=HumanMessage(content="hello"),
                    ),
                    current_user=SimpleNamespace(uid="user-1"),
                    db=object(),
                )
            ]

        self.assertEqual("error", events[-1]["status"])
        self.assertEqual("Error streaming messages: stream boom", events[-1]["error"])
        self.assertEqual("unexpected_error", events[-1]["error_type"])
        kwargs = partial.await_args.kwargs
        self.assertEqual("半句", kwargs["full_msg"].content)
        self.assertEqual("unexpected_error", kwargs["error_type"])
        self.assertEqual("run-1", kwargs["run_id"])

    async def test_stream_cancel_saves_partial_message(self) -> None:
        started = asyncio.Event()

        class BlockingAgent(FakeAgent):

            async def stream_messages_with_event(self, *_args, **_kwargs):
                yield raw_event(
                    "messages",
                    (
                        {
                            "event": "content-block-delta",
                            "index": 0,
                            "delta": {"type": "text-delta", "text": "半句"},
                        },
                        {"run_id": "model-run-1"},
                    ),
                )
                started.set()
                await asyncio.Event().wait()

        async def consume():
            async for _chunk in thread_service.stream_agent_response(
                agent_slug="test-agent",
                thread_id="thread-1",
                runtime_metadata={
                    "model_spec": "dashscope:qwen3.8-max",
                    "run_id": "run-1",
                    "request_id": "request-1",
                    "thread_id": "thread-1",
                    "worker_id": "worker-1",
                },
                thread_input_message=SimpleNamespace(
                    content="hello",
                    image_content=None,
                    msg_type="text",
                    msg_metadata={"attachment_file_ids": []},
                    langchain_msg=HumanMessage(content="hello"),
                ),
                current_user=SimpleNamespace(uid="user-1"),
                db=object(),
            ):
                pass

        with (
            use_agent(BlockingAgent()),
            patch.object(thread_service, "check_agent_interrupt_handler", new=no_interrupt),
            patch.object(thread_service.postgres_manager, "get_async_session_context", fake_session),
            patch.object(thread_service, "save_partial_message", AsyncMock()) as partial,
        ):
            task = asyncio.create_task(consume())
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        kwargs = partial.await_args.kwargs
        self.assertEqual("半句", kwargs["full_msg"].content)
        self.assertEqual("interrupted", kwargs["error_type"])
        self.assertEqual("run-1", kwargs["run_id"])

    async def test_resume_cancel_saves_checkpoint_before_partial_text(self):
        order = []
        class PartialResume(FakeAgent):
            async def stream_message_by_resume(self, *_args, **_kwargs):
                yield raw_event("messages", ({"event": "content-block-delta", "index": 0, "delta": {"type": "text-delta", "text": "恢复半句"}}, {"run_id": "model-1"}))
                raise asyncio.CancelledError()

        async def save_checkpoint(**kwargs):
            order.append("checkpoint")

        async def save_partial(*args, **kwargs):
            order.append("partial")
            self.assertEqual(kwargs["full_msg"].content, "恢复半句")

        with (
            use_agent(PartialResume(), slug="a"),
            patch.object(thread_service, "save_message_from_langgraph_state", save_checkpoint),
            patch.object(thread_service, "save_partial_message", save_partial),
            patch.object(thread_service.postgres_manager, "get_async_session_context", fake_session),
        ):
            with self.assertRaises(asyncio.CancelledError):
                async for _ in thread_service.resume_agent_response(
                    resume_input={"answer": "yes"}, thread_id="t", current_user=SimpleNamespace(uid="u"), db=object(),
                    runtime_metadata={"run_id": "r", "request_id": "q", "worker_id": "w", "agent_slug": "a", "model_spec": "test:model"},
                ):
                    pass
        self.assertEqual(order, ["checkpoint", "partial"])

    async def test_v3_delta_populates_loading_response(self) -> None:
        metadata = {"run_id": "model-run-1"}
        events = await self.collect_events(
            FakeAgent(
                events=(
                    raw_event(
                        "messages",
                        (
                            {
                                "event": "message-start",
                                "role": "ai",
                                "id": "message-1",
                            },
                            metadata,
                        ),
                    ),
                    raw_event(
                        "messages",
                        (
                            {
                                "event": "content-block-delta",
                                "index": 0,
                                "delta": {"type": "text-delta", "text": "OK"},
                            },
                            metadata,
                        ),
                    ),
                )
            )
        )

        loading_event = events[0]
        self.assertEqual("loading", loading_event["status"])
        self.assertEqual("OK", loading_event["response"])
        self.assertEqual(
            "OK",
            loading_event["stream_event"][0]["content_delta"],
        )
        self.assertEqual("finished", events[1]["status"])
        self.save_messages.assert_awaited_once()
        self.assertEqual("run-1", self.save_messages.await_args.kwargs["run_id"])

    async def test_v3_tool_call_populates_loading_stream_event(self) -> None:
        metadata = {"run_id": "model-run-1"}
        events = await self.collect_events(
            FakeAgent(
                events=(
                    raw_event(
                        "messages",
                        (
                            {
                                "event": "message-start",
                                "role": "ai",
                                "id": "message-1",
                            },
                            metadata,
                        ),
                    ),
                    raw_event(
                        "messages",
                        (
                            {
                                "event": "content-block-finish",
                                "index": 0,
                                "content": {
                                    "type": "tool_call",
                                    "id": "call-1",
                                    "name": "search",
                                    "args": {"query": "agent events"},
                                },
                            },
                            metadata,
                        ),
                    ),
                )
            )
        )

        loading = [event for event in events if event["status"] == "loading"]
        self.assertEqual(1, len(loading))
        self.assertEqual(
            {
                "type": "tool_call",
                "message_id": "message-1",
                "thread_id": "thread-1",
                "tool_call_id": "call-1",
                "name": "search",
                "args": {"query": "agent events"},
                "index": 0,
            },
            loading[0]["stream_event"][0],
        )

    async def test_v2_messages_and_empty_chunks_do_not_abort_stream(self):
        for message in (AIMessage(content="OK"), AIMessageChunk(content="OK"), AIMessageChunk(content="")):
            with self.subTest(message=message):
                events = await self.collect_events(FakeAgent(events=(raw_event("messages", (message, {})),)))
                self.assertEqual(events[-1]["status"], "finished")
                loading = [event for event in events if event["status"] == "loading"]
                self.assertEqual([event["response"] for event in loading], ["OK"] if message.content else [])
    async def test_invalid_values_payload_yields_error_chunk(self) -> None:
        events = await self.collect_events(FakeAgent(events=(raw_event("values", None),)))

        self.assertEqual("error", events[-1]["status"])
        self.assertEqual("unexpected_error", events[-1]["error_type"])

    async def test_subagent_command_result_can_be_sent_as_json(self):
        command = Command(update={"messages": [ToolMessage(content="child result", tool_call_id="task-1")]})
        events = await self.collect_events(
            FakeAgent(
                events=(
                    raw_event("tools", {"event": "tool-completed", "output": command}),
                )
            )
        )
        output = events[0]["event"]["stream_data"]["output"]
        self.assertEqual(output["update"]["messages"][0]["content"], "child result")
        self.assertEqual(events[-1]["status"], "finished")

    async def test_stream_without_checkpoint_does_not_finish(self):
        class IncompleteAgent(FakeAgent):
            async def stream_messages_with_event(self, *_args, **_kwargs):
                yield raw_event("messages", (AIMessageChunk(content="部分输出"), {}))

        events = await self.collect_events(IncompleteAgent())
        self.assertEqual([event["status"] for event in events], ["loading", "error"])
        self.assertIn("agent_checkpoint", events[-1]["error"])

    async def test_checkpoint_read_failure_keeps_original_error_and_partial_body(self):
        class BrokenAgent(FakeAgent):
            async def stream_messages_with_event(self, *_args, **_kwargs):
                yield raw_event("messages", (AIMessageChunk(content="已收到"), {}))
                raise RuntimeError("model disconnected")

        agent = BrokenAgent()
        graph = SimpleNamespace(aget_state=AsyncMock(side_effect=RuntimeError("checkpoint offline")))
        agent.get_agent = AsyncMock(return_value=graph)
        events = await self.collect_events(agent)

        self.assertEqual([event["status"] for event in events], ["loading", "error"])
        self.assertIn("model disconnected", events[-1]["error"])
        self.save_messages.assert_not_awaited()
        self.save_partial.assert_awaited_once()
        saved = self.save_partial.await_args.kwargs
        self.assertEqual(saved["full_msg"].content, "已收到")
        self.assertEqual(saved["worker_id"], "worker-1")

    async def test_thread_supplies_run_and_worker_for_root_todos(self):
        todos = [{"content": "Read", "status": "pending"}]
        agent = FakeAgent(events=[raw_event("values", {"todos": todos})])
        events = await self.collect_events(agent)
        self.persist_state.assert_awaited_once_with("run-1", "worker-1", {"agent_todo": todos})
        self.assertEqual(events[0]["response"], {"agent_todo": todos})

    async def test_error_after_checkpoint_saves_emitted_snapshot_without_another_read(self):
        agent = FakeAgent()
        graph = SimpleNamespace(aget_state=AsyncMock())
        agent.get_agent = AsyncMock(return_value=graph)
        interrupt_handler = Mock(side_effect=RuntimeError("interrupt check failed"))

        events = await self.collect_events(agent, interrupt_handler=interrupt_handler)

        self.assertEqual([event["status"] for event in events], ["error"])
        self.assertIn("interrupt check failed", events[-1]["error"])
        self.assertIs(interrupt_handler.call_args.kwargs["checkpoint"], agent.final_snapshot)
        self.save_messages.assert_awaited_once()
        self.assertIs(self.save_messages.await_args.kwargs["checkpoint"], agent.final_snapshot)
        graph.aget_state.assert_not_awaited()

    async def test_agent_stream_error_yields_error_chunk(self) -> None:
        events = await self.collect_events(FakeAgent(error=RuntimeError("model failed")))

        self.assertEqual("error", events[-1]["status"])
        self.assertEqual("Error streaming messages: model failed", events[-1]["error"])
        self.assertEqual("unexpected_error", events[-1]["error_type"])

    async def test_chat_stream_loads_bound_model_into_runtime_context(self):
        agent = FakeAgent()
        await self.collect_events(
            agent,
            model_spec="deepseek:deepseek-v4-flash",
            agent_session_metadata={"model_spec": "dashscope:qwen3.8-max"},
        )
        self.assertEqual(agent.runtime_context.provider_id, "deepseek")
        self.assertEqual(agent.runtime_context.model, "deepseek-v4-flash")

    async def test_resume_stream_passes_command_without_human_message(self) -> None:
        agent = FakeAgent()
        current_user = SimpleNamespace(uid="user-1")

        with (
            use_agent(agent, agent_session_metadata={"model_spec": "deepseek:deepseek-v4-flash"}),
            patch(
                "backend.agents.services.session_service.save_message_from_langgraph_state",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "backend.agents.services.session_service.check_agent_interrupt_handler",
                new=no_interrupt,
            ),
        ):
            events = [
                json.loads(chunk)
                async for chunk in thread_service.resume_agent_response(
                    resume_input={"answer": "PostgreSQL"},
                    thread_id="thread-1",
                    runtime_metadata={
                        "run_id": "resume-run",
                        "request_id": "resume-request",
                        "model_spec": "dashscope:qwen3.8-max",
                        "worker_id": "worker-1",
                        "run_type": "resume",
                        "agent_slug": "test-agent",
                        "resume": {"answer": "PostgreSQL"},
                    },
                    current_user=current_user,
                    db=object(),
                )
            ]

        self.assertEqual({"answer": "PostgreSQL"}, agent.resume_input.resume)
        self.assertEqual("finished", events[-1]["status"])
        self.assertEqual(agent.runtime_context.provider_id, "dashscope")
        self.assertEqual(agent.runtime_context.model, "qwen3.8-max")

    async def test_resume_stream_error_yields_error_chunk(self) -> None:
        agent = FakeAgent(error=RuntimeError("resume failed"))
        current_user = SimpleNamespace(uid="user-1")

        with (
            use_agent(agent),
            patch.object(thread_service.postgres_manager, "get_async_session_context", fake_session),
            patch.object(thread_service, "save_partial_message", AsyncMock()),
        ):
            events = [
                json.loads(chunk)
                async for chunk in thread_service.resume_agent_response(
                    resume_input={"answer": "PostgreSQL"},
                    thread_id="thread-1",
                    runtime_metadata={
                        "model_spec": "dashscope:qwen3.8-max",
                        "run_id": "resume-run",
                        "request_id": "resume-request",
                        "worker_id": "worker-1",
                        "run_type": "resume",
                        "agent_slug": "test-agent",
                        "resume": {"answer": "PostgreSQL"},
                    },
                    current_user=current_user,
                    db=object(),
                )
            ]

        self.assertEqual("error", events[-1]["status"])
        self.assertEqual("Error during resume: resume failed", events[-1]["error"])
        self.assertEqual("resume_error", events[-1]["error_type"])


if __name__ == "__main__":
    unittest.main()
