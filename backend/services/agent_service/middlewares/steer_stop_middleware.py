"""在安全生命周期边界结束被转向的 Run，保留已完成的工具轮次。"""

from __future__ import annotations

from langchain.agents.middleware import AgentMiddleware, hook_config

from backend.infrastructure.database.session import session_context
from backend.services.agent_service.execution.queue_control import is_steerable_run
from backend.services.agent_service.repositories import AgentRunRepository, AgentRunRequestQueueRepository


def _last_message_has_tool_calls(state: object) -> bool:
    """判断模型最后一条消息是否仍需执行工具，避免跳过未执行的工具批次。"""
    messages = state.get("messages") if isinstance(state, dict) else None
    if not messages:
        return False
    last_message = messages[-1]
    if isinstance(last_message, dict):
        return bool(last_message.get("tool_calls"))
    return bool(getattr(last_message, "tool_calls", None))


async def should_stop_for_steer(run_id: str) -> bool:
    """检查当前会话的运行段能否转向，以及是否有待执行的转向输入。"""
    async with session_context() as db:
        run = await AgentRunRepository(db).get_run(run_id)
        if not is_steerable_run(run):
            return False
        return await AgentRunRequestQueueRepository(db).has_queued_steer_for_thread(
            str(run.thread_id)
        )


class SteerStopMiddleware(AgentMiddleware):
    """在安全点退出当前 Run，让队列优先执行转向请求。"""

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state, runtime):  # noqa: ARG002
        return await self._jump_if_steer_requested(runtime)

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state, runtime):
        """兜底处理无工具模型轮次，避免 steer 落在最后一次 abefore_model 之后。"""
        if _last_message_has_tool_calls(state):
            return None
        return await self._jump_if_steer_requested(runtime)

    async def _jump_if_steer_requested(self, runtime):
        run_id = getattr(getattr(runtime, "context", None), "run_id", None)
        if not run_id or not await should_stop_for_steer(str(run_id)):
            return None
        return {"jump_to": "end"}
