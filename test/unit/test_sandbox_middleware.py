"""命令输出限制不申请实例，不写入 Agent 状态。"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from langchain_core.messages import ToolMessage
from langgraph.types import Command

from backend.services.agent_service.middlewares.sandbox_middleware import MAX_EXECUTE_OUTPUT_BYTES, SandboxMiddleware


def request_for(name: str):
    return SimpleNamespace(tool_call={"name": name}, runtime=SimpleNamespace(state={}))


class SandboxMiddlewareTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.middleware = SandboxMiddleware()
        self.message = ToolMessage(content="文" * MAX_EXECUTE_OUTPUT_BYTES, tool_call_id="call")

    def test_file_operations_and_other_tools_pass_through_unchanged(self):
        for name in ("ls", "glob", "grep", "read_file", "write_file", "edit_file", "web_search"):
            with self.subTest(tool=name):
                request = request_for(name)
                handler = Mock(return_value=self.message)
                self.assertIs(self.middleware.wrap_tool_call(request, handler), self.message)
                handler.assert_called_once_with(request)
                self.assertEqual(request.runtime.state, {})

    def test_execute_truncates_on_byte_boundary_without_rewriting_state(self):
        request = request_for("execute")
        result = self.middleware.wrap_tool_call(request, Mock(return_value=self.message))
        self.assertEqual(result.content, "文" * (MAX_EXECUTE_OUTPUT_BYTES // 3) + "\n[output truncated]")
        self.assertEqual(result.tool_call_id, "call")
        self.assertEqual(request.runtime.state, {})

    async def test_async_execute_preserves_command_and_other_updates(self):
        command = Command(update={"messages": [self.message], "artifacts": ["/workspace/result"]})
        handler = AsyncMock(return_value=command)
        result = await self.middleware.awrap_tool_call(request_for("execute"), handler)
        self.assertIsInstance(result, Command)
        self.assertTrue(result.update["messages"][0].content.endswith("[output truncated]"))
        self.assertEqual(result.update["artifacts"], ["/workspace/result"])
        self.assertNotIn("sandbox", result.update)
        self.assertIs(command.update["messages"][0], self.message)

    async def test_async_calls_forward_cancellation_and_errors(self):
        for exc in (asyncio.CancelledError, RuntimeError):
            with self.subTest(error=exc), self.assertRaises(exc):
                await self.middleware.awrap_tool_call(request_for("execute"), AsyncMock(side_effect=exc))


if __name__ == "__main__":
    unittest.main()
