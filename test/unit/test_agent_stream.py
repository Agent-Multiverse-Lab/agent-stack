"""用原始图事件验证会话流解析，无需数据库和模型服务。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

from langchain_core.messages import ToolMessage
from langgraph.types import Command

from backend.services.agent_service.execution.agent_stream import AgentStreamResult, process_agent_stream
from backend.services.agent_service.stream_message import AgentCheckpoint, AgentStreamMessage


async def source(*events):
    for event in events:
        item = AgentStreamMessage.from_event(event) if isinstance(event, dict) else event
        if item is not None:
            yield item


def message(data, *, run="model", namespace=()):
    return AgentStreamMessage.from_event({
        "method": "messages", "params": {"data": (data, {"run_id": run}), "namespace": list(namespace)},
    })


def delta(text):
    return {"event": "content-block-delta", "delta": {"type": "text-delta", "text": text}}


class AgentStreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_changed_root_todos_are_saved_before_emitting(self):
        result = AgentStreamResult()
        checkpoint = SimpleNamespace(values={"todos": []})
        todos = [{"content": "Read", "status": "pending"}]
        persist = AsyncMock()
        events = source(
            {"method": "lifecycle", "params": {"data": {"event": "started"}}},
            {"method": "values", "params": {"data": {"todos": todos}}},
            {"method": "values", "params": {"namespace": ["child"], "data": {}}},
            {"method": "values", "params": {"data": {"todos": todos}}},
            {"method": "values", "params": {"data": {"todos": []}}},
            AgentStreamMessage(AgentCheckpoint(checkpoint)),
        )
        chunks = process_agent_stream(events, thread_id="t", result=result, persist_state=persist)
        self.assertEqual((await anext(chunks))["agent_state"], {"agent_todo": todos})
        persist.assert_awaited_once_with({"agent_todo": todos})
        self.assertEqual((await anext(chunks))["agent_state"], {"agent_todo": []})
        self.assertEqual(persist.await_args_list, [call({"agent_todo": todos}), call({"agent_todo": []})])
        self.assertEqual([item async for item in chunks], [])
        self.assertIs(result.final_checkpoint(), checkpoint)

    async def test_v3_reasoning_does_not_enter_partial_body(self):
        events = source(
            message({"event": "message-start", "id": "model-1"}),
            message({"event": "content-block-delta", "delta": {"type": "reasoning-delta", "reasoning": "检查数据"}}),
            message(delta("正文")),
        )
        result = AgentStreamResult()
        chunks = [c async for c in process_agent_stream(events, thread_id="thread-1", result=result)]
        self.assertEqual(chunks[0], {
            "type": "agent.session.turn.reasoning.delta", "message_id": "model-1",
            "namespace": [], "index": 0, "delta": "检查数据",
        })
        self.assertEqual(result.partial_message().content, "正文")

    async def test_interleaved_namespaces_keep_distinct_ids_on_failure(self):
        async def broken():
            yield message({"event": "message-start", "id": "a"}, namespace=["A"])
            yield message({"event": "message-start", "id": "b"}, namespace=["B"])
            yield message(delta("半"), namespace=["B"])
            yield message(delta("另一条消息"), namespace=["A"])
            yield message(delta("句"), namespace=["B"])
            raise RuntimeError("disconnected")

        result = AgentStreamResult()
        ids = []
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            async for chunk in process_agent_stream(broken(), thread_id="t", result=result):
                ids.append(chunk["message_id"])
        self.assertEqual(ids, ["b", "a", "b"])
        self.assertEqual(result.partial_message().content, "半句")
        self.assertIsNone(result.checkpoint)

    async def test_tool_call_is_emitted_once_with_complete_arguments_and_matched_output(self):
        command = Command(update={"messages": [
            ToolMessage(content="other", tool_call_id="call-2"),
            ToolMessage(content="found", tool_call_id="call-1"),
        ]})
        block = {"type": "tool_call", "id": "call-1", "name": "search", "args": {"q": "完整"}}
        finished = {"event": "tool-finished", "tool_call_id": "call-1", "output": command}
        events = source(
            message({"event": "content-block-delta", "delta": {"type": "tool-call-delta", "args": "{"}}),
            message({"event": "content-block-finish", "content": block, "index": 0}),
            {"method": "tools", "params": {"data": {"event": "tool-started", "tool_call_id": "call-1"}}},
            {"method": "tools", "params": {"data": finished}},
        )
        result = AgentStreamResult()
        chunks = [c async for c in process_agent_stream(events, thread_id="t", result=result)]
        json.dumps(chunks)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0]["args"], {"q": "完整"})
        self.assertEqual(chunks[1]["type"], "agent.session.turn.tool.started")
        self.assertEqual(chunks[2]["output"]["content"], "found")
        self.assertIs(finished["output"], command)
        self.assertIsNone(result.partial_message())

    async def test_thread_filter_precedes_audit_and_model_ids_fall_back_to_run(self):
        def model_event(seq, data, thread="t"):
            return {
                "method": "messages", "seq": seq,
                "params": {"timestamp": 100 + seq, "data": (data, {"run_id": "model", "thread_id": thread})},
            }

        thinking = {"event": "content-block-delta", "delta": {"type": "thinking-delta", "thinking": "检查"}}
        nested = {"event": "content-block-delta", "delta": {"fields": {"type": "text-delta", "text": "答案"}}}
        events = source(
            model_event(1, {"event": "message-start"}),
            model_event(2, thinking),
            model_event(3, delta("private"), "other"),
            model_event(4, nested),
        )
        audit = AsyncMock()
        result = AgentStreamResult()
        chunks = [c async for c in process_agent_stream(events, thread_id="t", result=result, audit=audit)]
        self.assertEqual([c.args[0].seq for c in audit.consume.await_args_list], [1, 2, 4])
        self.assertEqual([c["message_id"] for c in chunks], ["model", "model"])
        self.assertEqual(chunks[0]["delta"], "检查")
        self.assertEqual(chunks[1]["delta"], "答案")
        self.assertEqual(result.partial_message().content, "答案")
        self.assertEqual(thinking["delta"]["type"], "thinking-delta")
        self.assertIn("fields", nested["delta"])

    async def test_command_cannot_expose_unrelated_graph_state(self):
        command = Command(update={"messages": [ToolMessage(content="private", tool_call_id="other")]})
        audit = AsyncMock()
        for kind, output in (
            ("tool-finished", command),
            ("tool-result", command),
            ("tool-finished", ToolMessage(content="private", tool_call_id="other")),
        ):
            data = {"event": kind, "tool_call_id": "current", "output": output}
            stream = source({"method": "tools", "seq": 1, "params": {"timestamp": 123, "data": data}})
            with self.assertRaisesRegex(ValueError, "ToolMessage"):
                await anext(process_agent_stream(stream, thread_id="t", result=AgentStreamResult(), audit=audit))
        audit.consume.assert_not_awaited()

    async def test_audit_and_public_event_share_short_circuit_type(self):
        data = {"event": "tool-result", "tool_call_id": "abc", "output": {"content": "blocked"}}
        event = AgentStreamMessage.from_event({"method": "tools", "seq": 1, "params": {"timestamp": 123, "data": data}})
        audit = AsyncMock()
        chunks = process_agent_stream(source(event), thread_id="t", result=AgentStreamResult(), audit=audit)
        [chunk] = [item async for item in chunks]
        self.assertIs(audit.consume.await_args.args[0], event)
        self.assertEqual(event.type, "agent.session.turn.tool.result")
        self.assertEqual(chunk["type"], event.type)
