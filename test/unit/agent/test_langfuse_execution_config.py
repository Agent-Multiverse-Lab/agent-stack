import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

from langchain.messages import HumanMessage
from langgraph.stream.transformers import CustomTransformer
from langgraph.types import Command

from backend.infrastructure.observability.langfuse import with_langfuse_config
from backend.services.agent_service.base_agent import BaseAgent
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.execution import runner as thread_service
from backend.services.agent_service.stream_message import AgentCheckpoint, AgentStreamMessage, GraphEvent, ModelEvent, ToolEvent

MODEL_SPEC = "test-provider:test-model"


class _EventStream:
    def __init__(self, events):
        self.events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def __aiter__(self):
        for event in self.events:
            yield event


class _Graph:
    def __init__(self, events=()) -> None:
        self.events = events
        self.calls = []
        self.aget_state = AsyncMock(return_value=SimpleNamespace())

    async def astream_events(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return _EventStream(self.events)


class _Agent(BaseAgent):
    def __init__(self, graph):
        self.get_agent = AsyncMock(return_value=graph)


class LangfuseExecutionConfigTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.agent_session = SimpleNamespace(uid="user-1", thread_id="thread-1", agent_id="LeaderAgent", deleted_at=None)
        self.agent_record = SimpleNamespace(slug="LeaderAgent", agent_config={})

    async def test_stream_messages_uses_typed_context_and_checkpoint_identity(self):
        graph = _Graph()
        agent = _Agent(graph)
        context = BaseContext(thread_id="thread-1", uid="user-1", system_prompt="custom")

        chunks = [event async for event in agent.stream_messages_with_event(["hello"], runtime_context=context)]

        self.assertIsInstance(chunks[0].payload, AgentCheckpoint)
        agent.get_agent.assert_awaited_once_with(context)
        self.assertIs(agent.get_agent.await_args.args[0], context)
        [(args, kwargs)] = graph.calls
        self.assertEqual(args, ())
        self.assertEqual(kwargs["input"], {"messages": ["hello"]})
        self.assertIs(kwargs["context"], context)
        self.assertEqual(kwargs["config"], {"configurable": {"thread_id": "thread-1", "uid": "user-1"}})

    async def test_chat_and_resume_end_with_checkpoint_from_trace_config(self):
        callbacks = [object()]
        metadata = {"run_id": "run-1"}
        tags = ["chat", "LeaderAgent"]

        for method, graph_input in (
            ("stream_messages_with_event", ["hello"]),
            ("stream_message_by_resume", Command(resume={"answer": "yes"})),
        ):
            with self.subTest(method=method):
                values = {"messages": []}
                graph = _Graph([{"method": "values", "params": {"data": values}}])
                agent = _Agent(graph)
                stream = getattr(agent, method)(
                    graph_input,
                    runtime_context={"thread_id": "thread-1", "uid": "user-1"},
                    callbacks=callbacks,
                    metadata=metadata,
                    tags=tags,
                )
                events = [event async for event in stream]
                self.assertEqual(len(events), 2)
                self.assertTrue(all(isinstance(event, AgentStreamMessage) for event in events))
                self.assertEqual(events[0].payload, GraphEvent(EventType.STATE_UPDATED, values))
                self.assertIsInstance(events[-1].payload, AgentCheckpoint)
                self.assertIs(events[-1].payload.checkpoint, graph.aget_state.return_value)

                config = graph.calls[0][1]["config"]
                self.assertEqual(
                    {"thread_id": "thread-1", "uid": "user-1"},
                    config["configurable"],
                )
                self.assertEqual(callbacks, config["callbacks"])
                self.assertEqual({"s2c_run_id": "run-1"}, config["metadata"])
                self.assertEqual({"run_id": "run-1"}, metadata)
                self.assertEqual(graph.calls[0][1]["transformers"], [CustomTransformer])
                self.assertEqual(tags, config["tags"])
                graph.aget_state.assert_awaited_once_with(config)

    async def test_v3_maps_explicit_types_and_preserves_source_identity(self):
        metadata = {"run_id": "model-1"}
        message = {"event": "message-start", "id": "m1"}
        tool = {"event": "tool-started", "tool_call_id": "a", "tool_name": "read_file", "input": {}}
        graph = _Graph([
            {"method": "values", "params": {"data": {"todos": ["parent"]}}},
            {"method": "values", "event_id": "evt", "params": {"namespace": ["child"], "data": {}, "interrupts": ("i",)}},
            {"method": "lifecycle", "params": {"data": {"event": "started"}}},
            {"method": "messages", "seq": 4, "params": {"namespace": ["child"], "timestamp": 10, "data": (message, metadata)}},
            {"method": "tools", "seq": 5, "params": {"timestamp": 11, "data": tool}},
            {"method": "tasks", "seq": 6, "params": {"data": {"id": "task"}}},
        ])
        events = [event async for event in _Agent(graph).stream_messages_with_event(["hello"])]
        self.assertEqual(len(events), 6)
        self.assertTrue(all(isinstance(event, AgentStreamMessage) for event in events))
        self.assertEqual([event.type for event in events], [
            "agent.session.state.updated", "agent.session.state.updated",
            "agent.session.turn.model.started", "agent.session.turn.tool.started",
            "agent.session.turn.task.updated", "agent.session.turn.checkpoint",
        ])
        self.assertEqual((events[1].event_id, events[1].interrupts), ("evt", ("i",)))
        self.assertEqual((events[2].namespace, events[2].seq, events[2].timestamp), (("child",), 4, 10))
        self.assertEqual(events[2].payload, ModelEvent(EventType.MODEL_STARTED, metadata, message_id="m1"))
        self.assertEqual(events[3].payload, ToolEvent(EventType.TOOL_STARTED, "a", tool_name="read_file", input={}))
        self.assertIsInstance(events[-1].payload, AgentCheckpoint)
        self.assertEqual(metadata, {"run_id": "model-1"})
        self.assertEqual(tool["event"], "tool-started")

    async def test_whole_state_messages_are_not_replayed_as_model_deltas(self):
        graph = _Graph([
            {"method": "messages", "params": {"data": (HumanMessage(content="history"), {})}},
            {"method": "messages", "params": {"data": ({"content": "history"}, {})}},
        ])
        stream = _Agent(graph).stream_messages_with_event(["hello"])
        [end] = [event async for event in stream]
        self.assertIsInstance(end.payload, AgentCheckpoint)

    async def test_broken_stream_keeps_delta_without_emitting_end(self):
        delta = {"event": "content-block-delta", "delta": {"type": "text-delta", "text": "半句"}}

        def broken():
            yield {"method": "messages", "params": {"data": (delta, {})}}
            raise RuntimeError("stream disconnected")

        graph = _Graph(broken())
        stream = _Agent(graph).stream_messages_with_event(["hello"])
        self.assertEqual((await anext(stream)).payload, ModelEvent(EventType.OUTPUT_TEXT_DELTA, delta="半句"))
        with self.assertRaisesRegex(RuntimeError, "stream disconnected"):
            await anext(stream)
        graph.aget_state.assert_not_awaited()

    def test_disabled_langfuse_keeps_metadata_without_callbacks(self):
        with patch(
            "backend.infrastructure.observability.langfuse.get_langfuse_handler",
            return_value=None,
        ):
            config = with_langfuse_config(
                user_id="user-1",
                thread_id="thread-1",
                agent_id="LeaderAgent",
                user_message_id="message-1",
                message_type="text",
                attachment_count=0,
                request_config={"run_id": "run-1"},
            )

        self.assertNotIn("callbacks", config)
        self.assertEqual("user-1", config["metadata"]["langfuse_user_id"])
        self.assertEqual("thread-1", config["metadata"]["langfuse_session_id"])
        self.assertEqual(["chat", "LeaderAgent"], config["tags"])

    async def test_thread_service_passes_langfuse_config_to_chat_stream(self):
        context = BaseContext.from_run(
            uid="user-1", thread_id="thread-1", run_id="run-1", request_id="request-1", model_spec=MODEL_SPEC,
        )
        graph = _Graph()
        agent = _Agent(graph)
        langfuse_config = {
            "callbacks": [object()],
            "metadata": {"run_id": "run-1"},
            "tags": ["chat", "LeaderAgent"],
        }
        input_message = SimpleNamespace(
            content="hello",
            image_content=None,
            msg_type="text",
            msg_metadata={"attachment_file_ids": ["file-1"]},
            langchain_msg=HumanMessage(content="hello"),
        )

        with (
            patch.object(
                thread_service,
                "_build_agent_runtime",
                AsyncMock(return_value=(self.agent_session, self.agent_record, agent, context)),
            ),
            patch.object(thread_service, "save_message_from_langgraph_state", AsyncMock(return_value=None)) as persist,
            patch.object(
                thread_service, "_resolve_agent_interrupt", wraps=thread_service._resolve_agent_interrupt,
            ) as interrupt,
            patch.object(
                thread_service,
                "with_langfuse_config",
                return_value=langfuse_config,
            ) as build_config,
        ):
            stream = thread_service.stream_agent_response(
                agent_slug="LeaderAgent",
                thread_id="thread-1",
                runtime_metadata={
                    "run_id": "run-1",
                    "request_id": "request-1",
                    "trigger_message_id": "42",
                    "config_snapshot": {"backend_id": "LeaderAgent", "model_spec": MODEL_SPEC},
                    "worker_id": "worker-1",
                },
                thread_input_message=input_message,
                current_user=SimpleNamespace(uid="user-1"),
                db=SimpleNamespace(),
            )
            events = [chunk async for chunk in stream]

        self.assertEqual(events[-1]["status"], "finished")
        agent.get_agent.assert_awaited_once()
        self.assertIs(context, agent.get_agent.await_args.args[0])
        self.assertIs(context, graph.calls[0][1]["context"])
        expected = {**langfuse_config, "metadata": {"s2c_run_id": langfuse_config["metadata"]["run_id"]}}
        self.assertEqual(expected, {
            key: graph.calls[0][1]["config"][key] for key in langfuse_config
        })
        graph.aget_state.assert_awaited_once_with(graph.calls[0][1]["config"])
        interrupt.assert_called_once()
        self.assertIs(interrupt.call_args.args[0], graph.aget_state.return_value)
        persist.assert_awaited_once()
        self.assertIs(context, persist.await_args.kwargs["context"])
        self.assertIs(graph.aget_state.return_value, persist.await_args.kwargs["checkpoint"])
        build_config.assert_called_once_with(
            user_id="user-1",
            thread_id="thread-1",
            agent_id="LeaderAgent",
            user_message_id="42",
            message_type="text",
            attachment_count=1,
            request_config={
                "run_id": "run-1",
                "request_id": "request-1",
                "run_type": "chat",
            },
        )

    async def test_thread_service_passes_langfuse_config_to_resume_stream(self):
        context = BaseContext.from_run(
            uid="user-1", thread_id="thread-1", run_id="resume-run", request_id="resume-request", model_spec=MODEL_SPEC,
        )
        graph = _Graph()
        interrupted = SimpleNamespace(tasks=[SimpleNamespace(interrupts=[object()])])
        completed = SimpleNamespace(tasks=[])
        graph.aget_state.side_effect = [interrupted, completed]
        agent = _Agent(graph)
        langfuse_config = {
            "callbacks": [object()],
            "metadata": {"run_id": "resume-run"},
            "tags": ["chat", "LeaderAgent"],
        }

        with (
            patch.object(
                thread_service, "_build_agent_runtime",
                AsyncMock(return_value=(self.agent_session, self.agent_record, agent, context)),
            ),
            patch.object(thread_service, "save_message_from_langgraph_state", AsyncMock(return_value=None)) as persist,
            patch.object(
                thread_service, "_resolve_agent_interrupt", wraps=thread_service._resolve_agent_interrupt,
            ) as interrupt,
            patch.object(
                thread_service,
                "with_langfuse_config",
                return_value=langfuse_config,
            ) as build_config,
        ):
            stream = thread_service.resume_agent_response(
                resume_input={"question-1": "continue"},
                thread_id="thread-1",
                runtime_metadata={
                    "run_id": "resume-run",
                    "request_id": "resume-request",
                    "agent_slug": "LeaderAgent",
                    "config_snapshot": {"backend_id": "LeaderAgent", "model_spec": MODEL_SPEC},
                    "worker_id": "worker-1",
                    "uid": "user-1",
                    "thread_id": "thread-1",
                },
                current_user=SimpleNamespace(uid="user-1"),
                db=SimpleNamespace(),
            )
            events = [chunk async for chunk in stream]

        self.assertEqual(events[-1]["status"], "finished")
        agent.get_agent.assert_awaited_once()
        self.assertIs(context, agent.get_agent.await_args.args[0])
        self.assertIs(context, graph.calls[0][1]["context"])
        expected = {**langfuse_config, "metadata": {"s2c_run_id": langfuse_config["metadata"]["run_id"]}}
        self.assertEqual(expected, {
            key: graph.calls[0][1]["config"][key] for key in langfuse_config
        })
        checkpoint_config = {"configurable": {"thread_id": "thread-1", "uid": "user-1"}}
        self.assertEqual(
            graph.aget_state.await_args_list,
            [call(checkpoint_config), call(graph.calls[0][1]["config"])],
        )
        self.assertEqual(interrupt.call_count, 2)
        self.assertIs(interrupt.call_args_list[0].args[0], interrupted)
        self.assertIs(interrupt.call_args_list[1].args[0], completed)
        persist.assert_awaited_once()
        self.assertIs(context, persist.await_args.kwargs["context"])
        self.assertIs(completed, persist.await_args.kwargs["checkpoint"])
        build_config.assert_called_once_with(
            user_id="user-1",
            thread_id="thread-1",
            agent_id="LeaderAgent",
            user_message_id="resume-request",
            message_type="resume",
            attachment_count=0,
            request_config={
                "run_id": "resume-run",
                "request_id": "resume-request",
                "run_type": "resume",
            },
        )


if __name__ == "__main__":
    unittest.main()
