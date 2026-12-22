"""无会话状态的协作工具，调用方身份只取自受信的运行上下文。"""

from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Annotated, Literal

from langchain.tools import ToolRuntime
from langchain_core.tools import ToolException
from langgraph.types import interrupt
from pydantic import Field

from backend.exception import AgentRunConflictError
from backend.extensions.tools.registry import register

COLLABORATION_PROMPT = """需要分工时使用 list_agents 选择角色。用 create_session 创建命名子会话，省略角色可继承当前角色。
用 list_sessions 查看当前会话和直属成员。用 send_task 给已有子会话追加工作，忙碌时会排队。
用 input_id 和 wait_inputs 等待委派完成，或用 get_result 查询。超时只结束本次等待，结束本轮会取消未完成的委派。
只有用户明确要求另开独立对话时才使用 root 模式。独立对话不参与父任务等待和取消。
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


@_collaboration_tool("创建协作会话")
async def create_session(
    name: str, description: str, runtime: ToolRuntime,
    agent_id: str | None = None, mode: Literal["child", "root"] = "child",
) -> dict:
    """在当前项目创建命名子会话或独立顶层对话并提交首条输入。默认继承当前角色。"""
    _check_parallel(runtime)
    return await runtime.context.collaboration.submit(
        tool_call_id=runtime.tool_call_id, description=description, agent_slug=agent_id, name=name, mode=mode,
    )


@_collaboration_tool("列出协作会话")
async def list_sessions(runtime: ToolRuntime) -> list[dict]:
    """列出当前会话与可追加任务的直属子会话，包含路径、轮次和当前等待状态。"""
    return await runtime.context.collaboration.list_sessions()


@_collaboration_tool("发起协作")
async def spawn_agent(agent_slug: str, description: str, runtime: ToolRuntime) -> dict:
    """按 list_agents 的 slug 在独立会话执行任务。说明目标和上下文，返回 thread_id 和 turn_id。"""
    _check_parallel(runtime)
    return await runtime.context.collaboration.submit(agent_slug=agent_slug, description=description, tool_call_id=runtime.tool_call_id)


@_collaboration_tool("提交协作输入")
async def submit_input(target: str, description: str, runtime: ToolRuntime) -> dict:
    """按 list_sessions 返回的直属子会话名称或完整路径提交任务。用返回的 input_id 等待或查询结果。"""
    _check_parallel(runtime)
    return await runtime.context.collaboration.submit(
        target=target, description=description, tool_call_id=runtime.tool_call_id,
    )


@_collaboration_tool("追加任务")
async def send_task(thread_id: str, description: str, runtime: ToolRuntime) -> dict:
    """向直属子会话追加工作并返回 input_id。忙碌时排队，派发后才分配 turn_id。"""
    _check_parallel(runtime)
    return await runtime.context.collaboration.submit(thread_id=thread_id, description=description, tool_call_id=runtime.tool_call_id)


@_collaboration_tool("查询协作结果")
async def get_result(runtime: ToolRuntime, input_id: str | None = None, turn_id: str | None = None) -> dict:
    """用 input_id 或 turn_id 查询一项委派的状态与结果。"""
    if bool(input_id) == bool(turn_id):
        raise ValueError("请指定一个输入或轮次")
    if input_id:
        return (await runtime.context.collaboration.inspect_inputs([input_id]))[0]
    return (await runtime.context.collaboration.inspect_turns([turn_id]))[0]


@_collaboration_tool("等待协作输入")
async def wait_inputs(
    input_ids: Annotated[list[str], Field(min_length=1)], runtime: ToolRuntime,
    timeout_seconds: Annotated[int, Field(ge=1, le=86400)] = 300,
) -> dict:
    """等待指定输入全部结束，包含尚未派发的排队输入。超时返回当前进度，任务继续执行。"""
    _check_parallel(runtime)
    tasks = await runtime.context.collaboration.inspect_inputs(input_ids)
    ready = True
    if not all(item["terminal"] for item in tasks):
        ready = interrupt({
            "name": "wait_for_inputs", "tool_call_id": runtime.tool_call_id, "mode": "all",
            "input_ids": list(dict.fromkeys(input_ids)),
            "deadline": (datetime.now(UTC) + timedelta(seconds=timeout_seconds)).isoformat(),
        })
        tasks = await runtime.context.collaboration.inspect_inputs(input_ids)
    return {"results": tasks, "wait_timed_out": not ready}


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


COLLABORATION_TOOLS = (
    list_agents, create_session, list_sessions, submit_input, get_result, wait_inputs, cancel_turn,
    # 保留已有检查点中的工具名。
    spawn_agent, send_task, get_turn, wait_for_turns,
)
