"""用原始图事件验证会话流解析，无需数据库和模型服务。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

from langchain_core.messages import ToolMessage
from langgraph.types import Command

from backend.agents.base_agent import AgentStreamEnd
from backend.agents.services.agent_stream import AgentStreamResult, process_agent_stream


async def source(*events):
    for event in events:
        yield event


def message(data, *, run="model", namespace=()):
    return {
        "method": "messages",
        "params": {"data": (data, {"run_id": run}), "namespace": list(namespace)},
    }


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
            AgentStreamEnd("agent_checkpoint", checkpoint),
        )
        chunks = process_agent_stream(events, thread_id="t", result=result, persist_state=persist)
        self.assertEqual((await anext(chunks))["content"], {"agent_todo": todos})
        persist.assert_awaited_once_with({"agent_todo": todos})
        self.assertEqual((await anext(chunks))["content"], {"agent_todo": []})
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
        self.assertEqual(chunks[0]["stream_event"], [{
            "type": "message_delta", "message_id": "model-1", "thread_id": "thread-1",
            "reasoning_content_delta": "检查数据",
        }])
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
                ids.append(chunk["stream_event"][0]["message_id"])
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
        self.assertEqual(chunks[0]["stream_event"][0]["args"], {"q": "完整"})
        self.assertEqual(chunks[1]["event"]["stream_data"]["event"], "tool-started")
        self.assertEqual(chunks[2]["event"]["stream_data"]["output"]["content"], "found")
        self.assertIs(finished["output"], command)
        self.assertIsNone(result.partial_message())

    async def test_legacy_text_and_tool_chunk_are_each_sent_once(self):
        events = source(message({
            "content": "正在查找",
            "tool_call_chunks": [{"id": "abc", "name": "search", "args": "{}", "index": 0}],
        }))
        result = AgentStreamResult()
        chunks = [c async for c in process_agent_stream(events, thread_id="t", result=result)]
        items = [item for chunk in chunks for item in chunk["stream_event"]]
        self.assertEqual([item["type"] for item in items], ["message_delta", "tool_call"])
        self.assertEqual(items[0]["message_id"], items[1]["message_id"])
        self.assertNotEqual(items[0]["message_id"], "None")
        self.assertEqual(result.partial_message().content, "正在查找")
