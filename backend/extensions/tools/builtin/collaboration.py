"""无会话状态的协作工具，调用方身份只取自受信的运行上下文。"""

from functools import wraps
from typing import Annotated, Literal

from langchain.tools import ToolRuntime
from langchain_core.tools import ToolException
from langgraph.types import interrupt
from pydantic import Field

from backend.exception import AgentRunConflictError
from backend.extensions.tools.registry import register

COLLABORATION_PROMPT = """需要独立分工时先用 list_agents 选择合适的 Agent，再用 spawn_agent 创建独立会话。
把目标、必要资料和交付要求写入任务。不要把相同任务反复转交。向空闲会话追加工作时使用 send_task。
创建任务只返回回执。需要结果时，用 wait_for_turns 等待，或用 get_turn 查询。结束本轮将取消未完成的委派。
若工具中有 ask_user，请单独调用，避免与发起或等待协作并行。"""


def _collaboration_tool(display_name: str):
    """让模型能修正参数或改用其他任务。检查点中断和基础设施异常继续向上抛出。"""

    def decorate(func):
        @wraps(func)
        async def invoke(*args, **kwargs):
            try:
                return await func(*args, **kwargs)
            except (ValueError, AgentRunConflictError) as exc:
                raise ToolException(str(exc)) from exc

        tool = register(category="collaboration", display_name=display_name)(invoke)
        tool.handle_tool_error = True
        return tool

    return decorate


def _check_parallel(runtime: ToolRuntime) -> None:
    messages = runtime.state.get("messages", []) if isinstance(runtime.state, dict) else []
    for message in reversed(messages):
        calls = getattr(message, "tool_calls", None)
        if calls:
            if any(call["name"] == "ask_user" for call in calls):
                raise ValueError("请先等待用户回答，再单独发起协作")
            return


@_collaboration_tool("列出智能体")
async def list_agents(runtime: ToolRuntime) -> list[dict]:
    """列出可以协作的智能体及其 slug、能力说明。"""
    return await runtime.context.collaboration.list_agents()


@_collaboration_tool("发起协作")
async def spawn_agent(agent_slug: str, description: str, runtime: ToolRuntime) -> dict:
    """按 list_agents 的 slug 在独立会话执行任务。说明目标和上下文，返回 thread_id 和 turn_id。"""
    _check_parallel(runtime)
    return await runtime.context.collaboration.submit(agent_slug=agent_slug, description=description, tool_call_id=runtime.tool_call_id)


@_collaboration_tool("追加任务")
async def send_task(thread_id: str, description: str, runtime: ToolRuntime) -> dict:
    """向已分化且空闲的会话追加一轮任务，沿用该会话的上下文并返回新 turn_id。"""
    _check_parallel(runtime)
    return await runtime.context.collaboration.submit(thread_id=thread_id, description=description, tool_call_id=runtime.tool_call_id)


@_collaboration_tool("查询任务")
async def get_turn(turn_id: str, runtime: ToolRuntime) -> dict:
    """查看本会话委派的轮次状态和最终结果。中途中断与恢复沿用同一 turn_id。"""
    return (await runtime.context.collaboration.inspect_turns([turn_id]))[0]


@_collaboration_tool("等待任务")
async def wait_for_turns(
    turn_ids: Annotated[list[str], Field(min_length=1)],
    runtime: ToolRuntime,
    mode: Literal["all", "any"] = "all",
) -> list[dict]:
    """等待全部或任一委派轮次结束，返回每轮状态与结果。多个任务放在同一次调用中。"""
    _check_parallel(runtime)
    if not turn_ids or mode not in {"all", "any"}:
        raise ValueError("请选择需要等待的任务和等待方式")
    turns = await runtime.context.collaboration.inspect_turns(turn_ids)
    ready = all if mode == "all" else any
    if not ready(item["terminal"] for item in turns):
        interrupt({
            "name": "wait_for_turns",
            "tool_call_id": runtime.tool_call_id,
            "turn_ids": list(dict.fromkeys(turn_ids)),
            "mode": mode,
        })
        turns = await runtime.context.collaboration.inspect_turns(turn_ids)
    return turns


@_collaboration_tool("取消任务")
async def cancel_turn(turn_id: str, runtime: ToolRuntime) -> dict:
    """取消本会话委派的指定轮次及其未结束的下级任务，保留其它轮次。"""
    return await runtime.context.collaboration.cancel_turn(turn_id)


COLLABORATION_TOOLS = (list_agents, spawn_agent, send_task, get_turn, wait_for_turns, cancel_turn)
