import unittest
from unittest.mock import AsyncMock, patch, sentinel

from backend.agents.buildin.subagents import SubAgentContext, SubAgentGraph
from backend.agents.library.subagents.image_processing import IMAGE_AGENT
from test.support.workspace import bind_context


class ImageProcessingAgentTest(unittest.IsolatedAsyncioTestCase):
    async def test_selected_mcp_tools_are_attached_to_common_graph(self):
        module = "backend.agents.buildin.subagents.subagent_graph"
        context = SubAgentContext(uid="user-1", thread_id="thread-1")
        bind_context(self, context)
        context.update_context(IMAGE_AGENT.context)
        context.update_context({"mcps": ["image_server"], "provider_id": "test-provider", "model": "test/model"})
        agent = SubAgentGraph()
        with (
            patch(f"{module}.load_chat_model", AsyncMock(return_value=sentinel.model)) as load_model,
            patch(f"{module}.get_mcp_tools", AsyncMock(return_value=(sentinel.image_tool,))) as get_tools,
            patch(f"{module}.list_mcp_servers", return_value=("image_server",)),
            patch(f"{module}.get_mcp_server_errors", return_value={}),
            patch(f"{module}.create_agent", return_value=sentinel.graph) as create_agent,
            patch.object(agent, "get_checkpointer", return_value=sentinel.checkpointer),
            patch.object(agent, "get_store", return_value=sentinel.store),
        ):
            result = await agent.get_agent(context)
        self.assertIs(result, sentinel.graph)
        get_tools.assert_awaited_once_with(["image_server"])
        load_model.assert_awaited_once_with(provider_id="test-provider", model_id="test/model")
        self.assertIs(create_agent.call_args.kwargs["model"], sentinel.model)
        from backend.extensions.tools.builtin.collaboration import COLLABORATION_TOOLS
        self.assertTrue(all(tool in create_agent.call_args.kwargs["tools"] for tool in COLLABORATION_TOOLS))
        self.assertIn(sentinel.image_tool, create_agent.call_args.kwargs["tools"])
        self.assertIs(create_agent.call_args.kwargs["checkpointer"], sentinel.checkpointer)
        self.assertIs(create_agent.call_args.kwargs["store"], sentinel.store)

    async def test_image_role_still_requires_available_mcp_tools(self):
        context = SubAgentContext(uid="user-1", thread_id="thread-1")
        bind_context(self, context)
        context.update_context(IMAGE_AGENT.context)
        with patch("backend.agents.buildin.subagents.subagent_graph.get_mcp_tools", AsyncMock(return_value=[])):
            with self.assertRaisesRegex(ValueError, "没有可用的 MCP 工具"):
                await SubAgentGraph().get_agent(context)
