"""真实 LangGraph 取消，包含并行工具、维护中途退出与重复清理。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import interrupt

from backend.services.agent_service.base_agent import BaseAgent
from backend.services.agent_service.execution.cancellation_cleanup import _cleanup_graph, clear_waitpoint


class _ToolsModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class CancellationCheckpointTest(unittest.IsolatedAsyncioTestCase):
    async def test_interrupt_cleanup_never_reexecutes_tools_or_loses_a_finished_result(self):
        executed = []

        @tool
        def work() -> str:
            """记录已完成工具。"""
            executed.append("work")
            return "保留结果"

        @tool
        def ask() -> str:
            """等待回答。"""
            executed.append("ask")
            return interrupt({"name": "ask_user"})

        for backend, outcome in (
            ("LeaderAgent", "cancelled"), ("SubAgentGraph", "cancelled"), ("LeaderAgent", "failed"),
        ):
            with self.subTest(backend=backend, outcome=outcome):
                executed.clear()
                memory = InMemorySaver()
                config = {"configurable": {"thread_id": "t", "uid": "u"}}
                response = AIMessage(content="", tool_calls=[
                    {"id": "done", "name": "work", "args": {}},
                    {"id": "waiting", "name": "ask", "args": {}},
                ])
                graph = create_agent(
                    _ToolsModel(messages=iter([response])), tools=[work, ask], checkpointer=memory,
                )
                await graph.ainvoke({"messages": [HumanMessage(content="开始")]}, config)
                self.assertTrue((await graph.aget_state(config)).interrupts)
                # 清理已写入 END 后连接中断。再次启动从真实保存的状态接着清理。
                original = graph.aupdate_state

                async def crash_after_end(*args, **kwargs):
                    await original(*args, **kwargs)
                    raise ConnectionError("丢失提交响应")

                with patch.object(graph, "aupdate_state", side_effect=crash_after_end):
                    with self.assertRaises(ConnectionError):
                        await clear_waitpoint(graph, config)
                session = SimpleNamespace(agent_session_metadata={"backend_id": backend})
                run = SimpleNamespace(id="r", uid="u", thread_id="t", request_id="req", agent_status=outcome)
                with (
                    patch.object(BaseAgent, "get_checkpointer", return_value=memory),
                    patch.object(BaseAgent, "get_store", return_value=None),
                ):
                    for _ in range(2):
                        await _cleanup_graph(AsyncMock(), session, run)
                state = await graph.aget_state(config)
                self.assertFalse(state.next)
                self.assertFalse(state.interrupts)
                self.assertCountEqual(executed, ["work", "ask"])
                results = [m for m in state.values["messages"] if isinstance(m, ToolMessage)]
                self.assertEqual(len(results), 2)
                expected = "[已取消]" if outcome == "cancelled" else "[执行中断，结果未知]"
                self.assertEqual({m.tool_call_id: m.content for m in results}, {"done": "保留结果", "waiting": expected})
