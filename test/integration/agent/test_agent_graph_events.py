"""使用内存检查点与真实 LangGraph v3 流验证工具和自定义事件。"""

import asyncio
import unittest
from contextlib import aclosing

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
from backend.services.agent_service.middlewares.tool_lifecycle import ToolLifecycleMiddleware
from backend.services.agent_service.stream_message import AgentCheckpoint, ToolEvent
from backend.worker.stream import map_stream_event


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
        events = [
            chunk
            async for chunk in process_agent_stream(
                stream,
                thread_id="t",
                result=result,
            )
            if "tool_call_id" in chunk
        ]
        self.assertEqual(attempts, 2)
        self.assertEqual([e["seq"] for e in events], sorted(e["seq"] for e in events))
        self.assertTrue(all(e["timestamp"] > 0 for e in events))
        retry = [e for e in events if e["tool_call_id"] == "retry"]
        self.assertEqual([e["type"] for e in retry], [EventType.TOOL_STARTED, EventType.TOOL_FINISHED])
        self.assertEqual(retry[-1]["output"]["content"], "validated")
        [blocked] = [e for e in events if e["tool_call_id"] == "blocked"]
        self.assertEqual((blocked["type"], blocked["output"]["status"]), (EventType.TOOL_RESULT, "error"))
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
