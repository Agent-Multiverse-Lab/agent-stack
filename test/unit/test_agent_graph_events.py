"""使用内存检查点与真实 LangGraph v3 流验证工具和自定义事件。"""

import asyncio
import json
import unittest
from contextlib import aclosing
from unittest.mock import AsyncMock, patch

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolCallTransformer, ToolNode
from langgraph.types import Command, interrupt

from backend.services.agent_service.base_agent import BaseAgent
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.execution.agent_stream import AgentStreamResult, process_agent_stream
from backend.services.agent_service.execution.runner import _build_stream_event
from backend.services.agent_service.execution.sse import format_agent_run_sse
from backend.services.agent_service.middlewares.tool_lifecycle import ToolLifecycleMiddleware
from backend.services.agent_service.stream_message import AgentCheckpoint, ToolEvent
from backend.worker.stream import StreamEventSmoother, map_stream_event


def tool_graph(fn, inner=None):
    middleware = ToolLifecycleMiddleware()

    async def wrap(request, handler):
        if inner is None:
            return await middleware.awrap_tool_call(request, handler)
        return await middleware.awrap_tool_call(request, lambda req: inner(req, handler))

    builder = StateGraph(MessagesState)
    builder.add_node("tools", ToolNode([fn], awrap_tool_call=wrap, handle_tool_errors=False))
    builder.add_edge(START, "tools")
    return builder.compile(checkpointer=InMemorySaver(), transformers=[ToolCallTransformer])


def calls(*ids):
    return [AIMessage(content="", tool_calls=[{"name": "lookup", "id": call_id, "args": {}} for call_id in ids])]


class GraphEventTest(unittest.IsolatedAsyncioTestCase):
    async def test_v3_text_reaches_sse_once_with_same_message_identity(self):
        graph = create_agent(model=FakeListChatModel(responses=["你好"]), checkpointer=InMemorySaver())
        stream = BaseAgent().stream_messages_with_event(
            ["hello"],
            BaseContext(thread_id="t"),
            graph=graph,
            metadata={"run_id": "business-run"},
        )
        audit = AsyncMock()
        result = AgentStreamResult()
        smoother = StreamEventSmoother(run_id="business-run", character_limit=512, interval_ms=60_000)
        with patch("backend.worker.stream.write_stream_event", new_callable=AsyncMock) as write:
            async for chunk in process_agent_stream(stream, thread_id="t", result=result, audit=audit):
                if chunk["type"] == EventType.OUTPUT_TEXT_DELTA:
                    await smoother.append(_build_stream_event({"request_id": "q"}, "t", **chunk), "t")
            await smoother.release()
        write.assert_awaited_once()
        run_id, event_type, payload, thread_id = write.await_args.args
        frame = format_agent_run_sse(
            "1-0",
            {
                "run_id": run_id,
                "event_type": event_type,
                "thread_id": thread_id,
                "payload": payload,
            },
        )
        event = json.loads(frame.split("data: ", 1)[1])
        self.assertEqual((event["run_id"], event["thread_id"]), ("business-run", "t"))
        self.assertIn("event: agent.session.turn.output_text.delta\n", frame)
        self.assertEqual(event["type"], "agent.session.turn.output_text.delta")
        self.assertEqual(event["delta"], "你好")
        self.assertEqual(event["message_id"], result.final_checkpoint().values["messages"][-1].id)
        self.assertNotIn("checkpoint", frame)
        self.assertEqual(audit.consume.await_args_list[0].args[0].type, EventType.MODEL_STARTED)
        self.assertEqual(audit.consume.await_args_list[-1].args[0].type, EventType.MODEL_COMPLETED)

    async def test_retry_and_short_circuit_publish_only_final_results(self):
        attempts = 0

        @tool
        async def lookup():
            """查找测试数据。"""
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ValueError("private")
            return "before validation"

        async def validate(request, handler):
            if request.tool_call["id"] == "blocked":
                return ToolMessage(content="blocked", status="error", tool_call_id="blocked")
            try:
                await handler(request)
            except ValueError:
                result = await handler(request)
                return result.model_copy(update={"content": "validated"})
            self.fail("首次调用应当触发重试")

        stream = BaseAgent().stream_messages_with_event(
            calls("retry", "blocked"),
            graph=tool_graph(lookup, validate),
        )
        result = AgentStreamResult()
        audit = AsyncMock()
        events = [
            chunk
            async for chunk in process_agent_stream(
                stream,
                thread_id="t",
                result=result,
                audit=audit,
            )
            if "tool_call_id" in chunk
        ]
        self.assertEqual(attempts, 2)
        self.assertEqual([e["seq"] for e in events], sorted(e["seq"] for e in events))
        self.assertTrue(all(e["timestamp"] > 0 for e in events))
        self.assertEqual([c.args[0].seq for c in audit.consume.await_args_list], [e["seq"] for e in events])
        retry = [e for e in events if e["tool_call_id"] == "retry"]
        self.assertEqual([e["type"] for e in retry], [EventType.TOOL_STARTED, EventType.TOOL_FINISHED])
        self.assertEqual(retry[-1]["output"]["content"], "validated")
        [blocked] = [e for e in events if e["tool_call_id"] == "blocked"]
        self.assertEqual((blocked["type"], blocked["output"]["status"]), (EventType.TOOL_RESULT, "error"))
        self.assertEqual([c.args[0].type for c in audit.consume.await_args_list], [e["type"] for e in events])
        self.assertNotIn("private", str(events))
        self.assertEqual(len(result.final_checkpoint().values["messages"]), 3)

    async def test_interrupt_and_resume_have_separate_lifecycles(self):
        @tool
        def lookup():
            """等待用户恢复。"""
            return interrupt("continue?")

        context = BaseContext(thread_id="resume-graph")
        graph = tool_graph(lookup)
        agent = BaseAgent()
        stream = agent.stream_messages_with_event(calls("ask"), context, graph=graph)
        first = [event async for event in stream]
        self.assertIsInstance(first[-1].payload, AgentCheckpoint)
        self.assertTrue(first[-1].payload.checkpoint.interrupts)
        tool_events = [e.payload for e in first[:-1] if isinstance(e.payload, ToolEvent)]
        self.assertEqual([e.type for e in tool_events], [EventType.TOOL_STARTED, EventType.TOOL_ERROR])
        self.assertEqual(tool_events[-1].message, "GraphInterrupt")

        resumed = agent.stream_message_by_resume(Command(resume="yes"), context, graph=graph)
        second = [event async for event in resumed]
        self.assertFalse(second[-1].payload.checkpoint.interrupts)
        tool_events = [e.payload for e in second[:-1] if isinstance(e.payload, ToolEvent)]
        self.assertEqual([e.type for e in tool_events], [EventType.TOOL_STARTED, EventType.TOOL_FINISHED])
        self.assertEqual(tool_events[-1].output["content"], "yes")

    async def test_close_after_compression_event_stops_real_node_without_checkpoint(self):
        closed = asyncio.Event()
        release = asyncio.Event()

        async def work(state):
            try:
                writer = get_stream_writer()
                writer({"type": "unknown", "data": "private"})
                writer({"type": "s2c.context_compression", "status": "failed", "error": "private"})
                await release.wait()
                return {"messages": []}
            finally:
                closed.set()

        builder = StateGraph(MessagesState)
        builder.add_node("work", work)
        builder.add_edge(START, "work")
        graph = builder.compile()
        result = AgentStreamResult()
        stream = BaseAgent().stream_messages_with_event(["hello"], graph=graph)
        try:
            async with asyncio.timeout(5), aclosing(stream):
                async for chunk in process_agent_stream(stream, thread_id="t", result=result):
                    if chunk["type"] == EventType.STATE_UPDATED:
                        continue
                    name, payload = map_stream_event(chunk)
                    self.assertEqual(name, "agent.session.turn.context_compression.failed")
                    self.assertNotIn("private", str(payload))
                    break
            self.assertTrue(closed.is_set())
            self.assertIsNone(result.checkpoint)
        finally:
            release.set()
