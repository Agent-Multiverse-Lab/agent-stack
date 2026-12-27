"""将 LangGraph 快照投影到持久化消息，部分消息不结束轮次。"""

import json
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.types import StateSnapshot
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import Message
from backend.infrastructure.observability import logger
from backend.services.agent_service.execution.run_lifecycle import RunLifecycle, TurnSettlement
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository
from backend.services.agent_service.repositories.model_message_audit_repository import ModelMessageAuditRepository


def _resolve_interrupt_state(chunk: dict[str, Any]) -> dict:
    if chunk.get("status") == "waiting_for_turns":
        groups = chunk["groups"]
        if not groups or len({group["id"] for group in groups}) != len(groups):
            raise ValueError("协作等待点缺少唯一中断标识")
        return {"name": "cooperation_wait", "groups": groups}
    payload = chunk["pending_interrupt"]
    if not isinstance(payload, dict):
        raise ValueError("等待点载荷必须是对象")
    return payload


async def save_partial_message(
    agent_session_repo: AgentMessageRepository,
    thread_id: str,
    *,
    uid: str,
    full_msg: Any = None,
    error_message: str | None = None,
    error_type: str = "interrupted",
    run_id: str | None = None,
    request_id: str | None = None,
    worker_id: str | None = None,
    interrupt_run: bool = False,
    operation_id: str | None = None,
):
    """保存失败或中断时已经流出的部分输出。

    错误信息写入结构化 metadata（is_error / error_type / error_message），正文只取
    full_msg 的 content；Run 归属由 lock_output_persistence 校验；interrupt_run 时把
    interrupted 终态与消息放进同一个事务，避免消息写入而终态未提交。
    """
    try:
        extra_metadata = {
            "error_type": error_type,
            "is_error": True,
            "error_message": error_message or f"发生错误: {error_type}",
        }
        if full_msg:
            msg_dict = full_msg.model_dump() if hasattr(full_msg, "model_dump") else {}
            content = full_msg.content if hasattr(full_msg, "content") else str(full_msg)
            extra_metadata = msg_dict | extra_metadata
        else:
            content = ""

        run_repo = AgentRunRepository(agent_session_repo.session) if run_id else None
        if run_id:
            if not worker_id or not request_id:
                raise ValueError("持久化 AgentRun 部分输出需要当前 worker 和 request")
            locked_run = await run_repo.lock_output_persistence(
                run_id,
                uid=uid,
                worker_id=worker_id,
                agent_session_thread_id=thread_id,
                request_id=request_id,
            )
            if locked_run is None:
                raise ValueError(f"AgentRun 不存在: {run_id}")

        message = None
        if run_id and operation_id:
            audits = ModelMessageAuditRepository(agent_session_repo.session)
            existing = await audits.get(run_id=run_id, operation_id=operation_id)
            if existing is not None and existing.message_type != "model_audit":
                return existing  # checkpoint 已经转正本轮，不覆盖完整内容。
            message = await audits.reconcile_to_history(
                uid=uid, thread_id=thread_id, run_id=run_id, operation_id=operation_id,
                content=content, message_metadata={**extra_metadata, "stop_reason": error_type},
            )
        if message is None and full_msg is None and run_id:
            return None
        if message is None:
            message = await agent_session_repo.add_message_by_thread_id(
                thread_id=thread_id,
                user_id=uid,
                role="assistant",
                content=content,
                message_type="text",
                agent_run_id=run_id,
                request_id=request_id,
                msg_metadata=extra_metadata,
                commit=run_id is None,
            )
        if run_id and message is not None:
            await run_repo.set_output_message(
                run_id=run_id,
                output_message_id=int(message.id),
                worker_id=worker_id,
            )
            if interrupt_run:
                terminal = await run_repo.set_agent_terminal(
                    run_id, status="interrupted", worker_id=worker_id
                )
                if terminal.run is None or not terminal.changed:
                    raise ValueError(
                        "AgentRun 部分输出已写入但 interrupted 终态未能在同一事务提交"
                    )
            await agent_session_repo.session.commit()
        return message
    except Exception as e:
        if run_id:
            await agent_session_repo.session.rollback()
        logger.exception(f"Error saving message: {e}")
        if interrupt_run:
            raise
        return None



async def save_ai_message(
    *,
    db: AsyncSession,
    thread_id: str,
    user_id: str,
    agent_run_id: str,
    message: AIMessage,
) -> Message | None:
    """保存一条 LangGraph AI Message。"""

    message_repo = AgentMessageRepository(db)

    # 抽离toolcall消息，分流到toolcall表
    if hasattr(message, "model_dump"):
        ai_msg = message.model_dump()
    elif isinstance(message, dict):
        ai_msg = dict(message)
    else:
        return None

    # FIXEME: checkpoint 返回完整消息历史，已有 LangGraph Message 不重复插入。
    langgraph_message_id = ai_msg.get("id")
    if isinstance(langgraph_message_id, str) and langgraph_message_id:
        existing = await message_repo.get_message_by_langgraph_id(
            thread_id=thread_id,
            user_id=user_id,
            langgraph_message_id=langgraph_message_id,
        )
        if existing is not None:
            return existing

    ai_content = ai_msg.get("content", "")
    additional = ai_msg.get("additional_kwargs") or {}
    reasoning = "".join(
        block.get("reasoning", "") for block in ai_content
        if isinstance(block, dict) and block.get("type") == "reasoning"
        and isinstance(block.get("reasoning"), str)
    ) if isinstance(ai_content, list) else ""
    reasoning = reasoning or additional.get("reasoning_content", "")
    message_metadata = {}
    if isinstance(langgraph_message_id, str) and langgraph_message_id:
        message_metadata["langgraph_message_id"] = langgraph_message_id
    if reasoning:
        message_metadata["reasoning_content"] = reasoning
    tool_content = ai_msg.get("tool_calls", [])
    if not isinstance(tool_content, list):
        tool_content = []

    if isinstance(ai_content, list):
        if not tool_content:
            tool_content = [
                {
                    "id": content.get("id"),
                    "name": content.get("name"),
                    "args": content.get("args", {}),
                }
                for content in ai_content
                if isinstance(content, dict) and content.get("type") == "tool_call"
            ]
        ai_content = "\n".join(
            content.get("text", "")
            for content in ai_content
            if isinstance(content, dict) and isinstance(content.get("text"), str)
        )

    elif not isinstance(ai_content, str):
        ai_content = str(ai_content)

    saved_ai_message = None
    if isinstance(langgraph_message_id, str) and langgraph_message_id and agent_run_id:
        # 终态 reconcile：流式期间已落库的审计行按 operation_id 复用，转为普通
        # 输出，保留真实的 started_at / sequence / duration_ms / usage。
        saved_ai_message = await ModelMessageAuditRepository(db).reconcile_to_history(
            uid=user_id,
            thread_id=thread_id,
            run_id=agent_run_id,
            operation_id=langgraph_message_id,
            content=ai_content,
            message_metadata=message_metadata,
        )

    if saved_ai_message is None:
        saved_ai_message = await message_repo.add_message_by_thread_id(
            thread_id=thread_id,
            user_id=user_id,
            agent_run_id=agent_run_id,
            content=ai_content,
            role="ai",
            msg_metadata=message_metadata or None,
        )

    if saved_ai_message and tool_content:
        for tool_call in tool_content:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = tool_call.get("id")
            tool_name = tool_call.get("name")
            tool_arguments = tool_call.get("args", {})
            if (
                not isinstance(tool_call_id, str)
                or not isinstance(tool_name, str)
                or not isinstance(tool_arguments, dict)
            ):
                continue
            await message_repo.add_tool_call(
                message_id=int(saved_ai_message.id),
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                tool_arguments=tool_arguments,
                status="pending",
            )

    return saved_ai_message


async def save_tool_message(
    *,
    db: AsyncSession,
    message: ToolMessage,
) -> None:
    """保存一条 LangGraph Tool Message 的执行结果。"""

    agent_session_repo = AgentMessageRepository(db)

    if hasattr(message, "model_dump"):
        tool_message = message.model_dump()
    elif isinstance(message, dict):
        tool_message = dict(message)

    tool_call_id = tool_message.get("tool_call_id")
    tool_result = tool_message.get("content", "")

    # FIXME 这里需要关注下，这点可能存在返回的值为""的情况
    if not tool_call_id:
        return

    if isinstance(tool_result, list):
        tool_result = json.dumps(tool_result) if tool_result else ""
    else:
        tool_result = str(tool_result)

    await agent_session_repo.update_tool_call(
        tool_call_id=tool_call_id,
        tool_result=tool_result,
        status=tool_message.get("status", "success"),
    )


async def save_message_from_langgraph_state(
    *,
    thread_id: str,
    run_id: str,
    worker_id: str,
    context,
    checkpoint: StateSnapshot,
    db: AsyncSession,
    interrupt_chunks: list[dict[str, Any]] | None = None,
    partial_only: bool = False,
) -> TurnSettlement | None:
    """转换图消息。中途快照只保留已有内容，最终 checkpoint 交给 RunLifecycle 结算。"""
    async def persist_messages() -> Message | None:
        output = None
        for message in checkpoint.values.get("messages", []):
            if message.type == "ai":
                saved = await save_ai_message(
                    db=db, thread_id=thread_id, user_id=context.uid, agent_run_id=run_id, message=message,
                )
                # 完整 checkpoint 也包含历史消息，恢复时不能把父段回答当成本段输出。
                if saved is not None and str(saved.agent_run_id) == run_id:
                    output = saved
            elif message.type == "tool":
                await save_tool_message(db=db, message=message)
        return output

    if partial_only:
        runs = AgentRunRepository(db)
        await runs.lock_for_output_update(run_id, worker_id=worker_id)
        output = await persist_messages()
        if output is not None:
            await runs.set_output_message(run_id=run_id, output_message_id=int(output.id), worker_id=worker_id)
        await db.commit()
        return None

    if interrupt_chunks and len(interrupt_chunks) > 1:
        raise ValueError("存在多个独立人工等待点，无法安全恢复")
    return await RunLifecycle(db).settle_checkpoint(
        thread_id=thread_id, uid=str(context.uid), run_id=run_id, worker_id=worker_id,
        persist_messages=persist_messages,
        interrupt=_resolve_interrupt_state(interrupt_chunks[0]) if interrupt_chunks else None,
    )
