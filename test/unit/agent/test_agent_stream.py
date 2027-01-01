"""用原始图事件验证会话流解析，无需数据库和模型服务。"""

import json
import unittest

from langchain_core.messages import ToolMessage
from langgraph.types import Command

from backend.services.agent_service.execution.agent_stream import AgentStreamResult, process_agent_stream
from backend.services.agent_service.stream_message import AgentStreamMessage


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
