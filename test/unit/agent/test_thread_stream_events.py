"""会话流的事件投影、线程隔离和部分正文。"""

import json
import unittest

from langchain_core.messages import ToolMessage
from langgraph.types import Command, StateSnapshot

from backend.services.agent_service.event_types import AgentSessionEventType as Event
from backend.services.agent_service.execution.agent_stream import AgentStreamResult, process_agent_stream
from backend.services.agent_service.stream_message import AgentCheckpoint, AgentStreamMessage


def event(method, data, namespace=()):
    return AgentStreamMessage.from_event({"method": method, "params": {"data": data, "namespace": namespace}})


async def project(*events):
    async def stream():
        for item in events:
            yield item

    result = AgentStreamResult()
    chunks = [item async for item in process_agent_stream(stream(), thread_id="thread", result=result)]
    return chunks, result


class ThreadStreamEventTest(unittest.IsolatedAsyncioTestCase):
    async def test_text_and_tool_keep_message_identity_without_leaking_foreign_output(self):
        metadata = {"run_id": "model-run"}
        delta = {"event": "content-block-delta", "index": 0, "delta": {"type": "text-delta", "text": "OK"}}
        call = {"type": "tool_call", "id": "call-1", "name": "search", "args": {"query": "agent events"}}
        chunks, result = await project(
            event("messages", ({"event": "message-start", "role": "ai", "id": "message-1"}, metadata)),
            event("messages", (delta, {**metadata, "thread_id": "other"})),
            event("messages", (delta, metadata)),
            event("messages", ({"event": "content-block-finish", "index": 1, "content": call}, metadata)),
        )
        self.assertEqual(chunks, [
            {"type": Event.OUTPUT_TEXT_DELTA, "namespace": [], "message_id": "message-1", "index": 0, "delta": "OK"},
            {"type": Event.TOOL_CALL_ADDED, "namespace": [], "message_id": "message-1", "index": 1,
             "tool_call_id": "call-1", "name": "search", "args": call["args"]},
        ])
        self.assertEqual(result.partial_message().content, "OK")
        with self.assertRaisesRegex(RuntimeError, "agent_checkpoint"):
            result.final_checkpoint()

    async def test_root_todo_changes_and_tool_results_stop_at_the_final_checkpoint(self):
        todos = event("values", {"todos": [{"content": "search"}]})
        command = Command(update={"messages": [ToolMessage(content="child result", tool_call_id="task-1")]})
        snapshot = StateSnapshot(
            values={}, next=(), config={}, metadata=None, created_at=None, parent_config=None, tasks=(), interrupts=(),
        )
        chunks, result = await project(
            todos, todos, event("values", {"todos": ["private"]}, ("child",)),
            event("tools", {"event": "tool-finished", "tool_call_id": "task-1", "output": command}),
            event("values", {"todos": []}), AgentStreamMessage(AgentCheckpoint(snapshot)), todos,
        )
        update, tool, cleared = chunks
        self.assertEqual(update["agent_state"], {"agent_todo": [{"content": "search"}]})
        self.assertEqual(cleared["agent_state"], {"agent_todo": []})
        self.assertEqual(tool["tool_call_id"], "task-1")
        self.assertEqual(json.loads(json.dumps(tool))["output"]["content"], "child result")
        self.assertIsNone(result.partial_message())
        self.assertIs(result.final_checkpoint(), snapshot)
