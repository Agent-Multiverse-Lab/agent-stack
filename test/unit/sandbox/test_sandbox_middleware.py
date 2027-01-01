"""命令输出限制不申请实例，不写入 Agent 状态。"""

import asyncio
import unittest
from unittest.mock import patch

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest, ToolRuntime
from langgraph.types import Command

from backend.services.agent_service.backends.sandbox import SandboxServiceBackend
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.middlewares.sandbox_middleware import MAX_EXECUTE_OUTPUT_BYTES, SandboxMiddleware


def request_for(name: str, call_id: str = "call"):
    runtime = ToolRuntime(state={}, context=None, config={}, stream_writer=None, tool_call_id=call_id, store=None)
    return ToolCallRequest(
        tool_call={"name": name, "id": call_id, "args": {"size": MAX_EXECUTE_OUTPUT_BYTES}, "type": "tool_call"},
        tool=None,
        state=runtime.state,
        runtime=runtime,
    )


def render_output(request):
    return ToolMessage(content="文" * request.tool_call["args"]["size"], tool_call_id=request.tool_call["id"])


class SandboxMiddlewareTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.middleware = SandboxMiddleware()

    def test_only_execute_truncates_on_byte_boundary(self):
        for name in ("execute", "ls", "glob", "grep", "read_file", "write_file", "edit_file", "web_search"):
            with self.subTest(tool=name):
                request = request_for(name)
                result = self.middleware.wrap_tool_call(request, render_output)
                expected = "文" * MAX_EXECUTE_OUTPUT_BYTES
                if name == "execute":
                    expected = "文" * (MAX_EXECUTE_OUTPUT_BYTES // 3) + "\n[output truncated]"
                self.assertEqual(result.content, expected)
                self.assertEqual(result.tool_call_id, "call")
                self.assertEqual(request.runtime.state, {})

    async def test_async_execute_preserves_command_and_other_updates(self):
        async def execute(request):
            return Command(update={"messages": [render_output(request)], "artifacts": ["/workspace/result"]})

        result = await self.middleware.awrap_tool_call(request_for("execute"), execute)
        self.assertIsInstance(result, Command)
        self.assertTrue(result.update["messages"][0].content.endswith("[output truncated]"))
        self.assertEqual(result.update["artifacts"], ["/workspace/result"])
        self.assertNotIn("sandbox", result.update)

    async def test_parallel_command_logs_use_real_exit_codes_without_exposing_commands(self):
        backend = SandboxServiceBackend(context=BaseContext(run_id="run", thread_id="thread"))

        async def execute(context, command, timeout):
            await asyncio.sleep(0)
            if command == "private-a":
                raise ValueError("private-error")
            return {"exit_code": 17, "output": "private-output"}

        async def handler(request):
            result = await backend.aexecute("private-" + request.tool_call["id"])
            return ToolMessage(content=result.output, tool_call_id=request.tool_call["id"])

        requests = [request_for("execute", name) for name in ("a", "b")]
        with patch("backend.sandbox.client.execute", execute), self.assertLogs("s2c", "WARNING") as logs:
            await asyncio.gather(*(self.middleware.awrap_tool_call(req, handler) for req in requests))
            await backend.aexecute("private-other")
        output = "\n".join(logs.output)
        self.assertIn("run_id=run thread_id=thread tool_call_id=a tool=execute exit_code=1 reason=sandbox_unavailable exception=ValueError", output)
        self.assertIn("tool_call_id=b tool=execute exit_code=17 reason=nonzero_exit", output)
        self.assertIn("tool_call_id=- tool=execute exit_code=17", output)
        self.assertNotIn("private-", output)

    async def test_async_calls_forward_cancellation_and_errors(self):
        async def wait_for_output(request):
            return await pending

        for exc in (asyncio.CancelledError, RuntimeError):
            pending = asyncio.Future()
            if exc is asyncio.CancelledError:
                pending.cancel()
            else:
                pending.set_exception(exc())
            with self.subTest(error=exc), self.assertRaises(exc):
                await self.middleware.awrap_tool_call(request_for("execute"), wait_for_output)
