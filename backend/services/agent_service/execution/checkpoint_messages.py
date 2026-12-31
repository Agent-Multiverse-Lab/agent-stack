"""将 LangGraph 快照投影到持久化消息，部分消息不结束轮次。"""

from datetime import UTC, datetime
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.types import StateSnapshot
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, Message
from backend.infrastructure.observability import logger
from backend.services.agent_service.execution.run_lifecycle import RunLifecycle, TurnSettlement
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository
from backend.services.agent_service.repositories.model_message_audit_repository import ModelMessageAuditRepository
from backend.services.agent_service.repositories.tool_message_audit_repository import ToolMessageAuditRepository
from backend.services.agent_service.stream_message import json_safe
from backend.services.agent_service.tool_results import tool_declarations, tool_output_content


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

    if hasattr(message, "model_dump"):
        ai_msg = message.model_dump()
    elif isinstance(message, dict):
        ai_msg = dict(message)
    else:
        return None

    # checkpoint 返回完整历史，已保存的模型声明仍属于原来的执行段。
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
                block for block in ai_content if isinstance(block, dict) and block.get("type") == "tool_call"
            ]
        ai_content = "\n".join(
            content.get("text", "")
            for content in ai_content
            if isinstance(content, dict) and isinstance(content.get("text"), str)
        )

    elif not isinstance(ai_content, str):
        ai_content = str(ai_content)

    if tool_content:
        # 声明用于确认调用来源和历史搜索的可见范围，不代表工具已执行。
        message_metadata["tool_calls"] = tool_declarations(tool_content)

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

    return saved_ai_message


async def _reconcile_tool_errors(
    db: AsyncSession, *, run_id: str, worker_id: str, errors: list[tuple[Message, ToolMessage]],
    rejected_calls: set[tuple[str, str]], interrupted: bool,
) -> None:
    """只接受已验证的审批拒绝或本段尚未裁决的工具异常，忽略历史和已完成的输出。"""
    run = await db.get(AgentRun, run_id)
    tools = ToolMessageAuditRepository(db)
    pending = {} if interrupted else await tools.pending_error_sources(run_id)
    for source, message in errors:
        call_id = message.tool_call_id
        source_id = (source.msg_metadata or {}).get("langgraph_message_id")
        rejected = (source_id, call_id) in rejected_calls
        # 审批由仓储沿显式的 resume 链校验来源，普通错误必须属于尚待裁决的执行。
        if not rejected and pending.get(call_id) != source.id:
            continue

        output = json_safe(message)
        fields = dict(
            uid=run.uid, thread_id=run.thread_id, run_id=run.id, request_id=run.request_id,
            worker_id=worker_id, tool_call_id=call_id, output=output, finished_at=datetime.now(UTC),
            error_message=tool_output_content(output) or "工具执行失败",
        )
        if rejected:
            await tools.record_unstarted_result(
                **fields, sequence=None, namespace=[], source_model_message_id=source.id,
            )
        else:
            await tools.fail(**fields, duration_ms=None, finished_sequence=None)
            pending.pop(call_id)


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
    rejected_calls: set[tuple[str, str]] | None = None,
) -> TurnSettlement | None:
    """转换图消息。中途快照只保留已有内容，最终 checkpoint 交给 RunLifecycle 结算。"""
    async def persist_messages() -> Message | None:
        output = source = None
        errors = []
        for message in checkpoint.values.get("messages", []):
            if message.type == "ai":
                source = await save_ai_message(
                    db=db, thread_id=thread_id, user_id=context.uid, agent_run_id=run_id, message=message,
                )
                # 完整 checkpoint 也包含历史消息，恢复时不能把父段回答当成本段输出。
                if source is not None and str(source.agent_run_id) == run_id:
                    output = source
            elif message.type == "tool":
                if source is not None and message.status == "error" and message.tool_call_id:
                    errors.append((source, message))
            else:
                source = None
        if errors and (rejected_calls or not (partial_only or interrupt_chunks)):
            await _reconcile_tool_errors(
                db, run_id=run_id, worker_id=worker_id, errors=errors, rejected_calls=rejected_calls or set(),
                interrupted=partial_only or bool(interrupt_chunks),
            )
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
