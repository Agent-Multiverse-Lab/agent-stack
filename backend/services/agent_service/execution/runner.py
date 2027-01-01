"""将聊天和恢复交给图执行，按持久化结果发布流事件。"""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from functools import partial
from typing import Any

from langchain.messages import HumanMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot
from sqlalchemy.ext.asyncio import AsyncSession

import backend.services.agent_service.buildin as agent
from backend.infrastructure.database import Agent, AgentSession, User, postgres_manager
from backend.infrastructure.observability import log_identifier, logger
from backend.infrastructure.observability.langfuse import with_langfuse_config
from backend.services.agent_service import AgentStateDTO, BaseAgent
from backend.services.agent_service.attachments import materialize_attachments
from backend.services.agent_service.base_agent import build_agent_input_config
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.execution.agent_stream import AgentStreamResult, process_agent_stream
from backend.services.agent_service.execution.checkpoint_messages import save_message_from_langgraph_state, save_partial_message
from backend.services.agent_service.execution.input_config import pop_config_snapshot
from backend.services.agent_service.execution.input_messages import AgentInputMsg
from backend.services.agent_service.execution.manifest import build_manifest, fingerprint
from backend.services.agent_service.execution.message_audit import MessageAuditCollector
from backend.services.agent_service.execution.run_lifecycle import TurnSettlement
from backend.services.agent_service.execution.waitpoints import build_agent_interrupt_message
from backend.services.agent_service.middlewares.tool_approval import rejected_tool_calls, resume_decisions
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRepository, AgentRunRepository, AgentSessionRepository
from backend.services.agent_service.sessions.access import dialog_run_type
from backend.services.extension_service.skills import SkillService
from backend.services.workspace_service import require_workdir


async def _build_agent_runtime(
    agent_slug: str | None,
    user: User,
    thread_id: str | None,
    db: AsyncSession,
    run_id: str,
    request_id: str,
    config_snapshot: dict,
    created_by_run_id: str | None = None,
    run_type: str = "chat",
    worker_id: str = "",
) -> tuple[AgentSession, Agent, BaseAgent, BaseContext]:
    """按角色 slug 读取数据库属性，并为本次 Run 创建执行实例。"""
    agent_repo = AgentRepository(db)
    agent_session_repo = AgentSessionRepository(db)

    if not thread_id:
        raise ValueError("当前会话不存在")

    current_thread = await agent_session_repo.get_agent_session_by_thread_id_for_user(
        thread_id=thread_id,
        user_id=str(user.uid),
    )

    if not current_thread:
        raise ValueError("当前会话不存在")

    if agent_slug is None and run_type == "resume":
        agent_slug = str(current_thread.agent_id)
    if not agent_slug:
        raise ValueError("未配置agent")
    if current_thread.agent_id != agent_slug:
        raise ValueError(f"当前会话未绑定智能体：{agent_slug}")

    agent_record = await agent_repo.get_by_slug_for_run_type(
        slug=agent_slug, run_type=await dialog_run_type(db, current_thread) if run_type == "chat" else run_type,
    )

    if not agent_record:
        raise ValueError("当前智能体不存在")

    if not agent_record.slug.strip() or not agent_record.name.strip():
        raise ValueError("Agent slug 和名称不能为空")
    defaults = dict(config_snapshot)
    if defaults.pop("backend_id", None) != agent_record.backend_id:
        raise ValueError("运行配置快照与智能体后端不一致")
    agent_class = agent.get_agent_class(agent_record.backend_id)
    skills = defaults.pop("skills", None)
    preload_skills = defaults.pop("preload_skills", [])
    tool_approval_mode = defaults.pop("tool_approval_mode", "default")
    context = agent_class.agent_context.from_run(
        uid=str(user.uid),
        thread_id=thread_id,
        run_id=run_id,
        request_id=request_id,
        model_spec=defaults.pop("model_spec"),
        defaults=defaults,
        created_by_run_id=created_by_run_id,
    )
    context.agent_slug = str(agent_record.slug)
    context.worker_id = worker_id
    context.tool_approval_mode = tool_approval_mode
    context.workdir_path = getattr(current_thread, "workdir_path", None)
    await require_workdir(str(user.uid), context.workdir_path)
    instance = agent_class()
    # MCP 发现可能访问外部服务，在获取 Skill 发布锁之前完成。
    if worker_id:
        tools, mcp_names = await instance.prepare_tools(context)
    context.skill_runtime = await SkillService(db).prepare_for_run(
        uid=str(user.uid), thread_id=thread_id, agent_slug=agent_record.slug, builtin_root=context.skill_root,
        selected=skills, preload=preload_skills,
    )
    if worker_id:
        manifest = build_manifest(
            run_type=run_type, agent_slug=str(agent_record.slug), backend_id=str(agent_record.backend_id),
            context=context, tools=tools, mcp_names=mcp_names, skills=skills, preload_skills=preload_skills,
            model_retry_times=instance.model_retry_times,
        )
        await AgentRunRepository(db).record_run_manifest(
            run_id, worker_id=worker_id, manifest=manifest, fingerprint=fingerprint(manifest),
        )
    context.skill_root = context.skill_runtime.root
    return current_thread, agent_record, instance, context


def _pending_interrupts(checkpoint) -> list:
    return [
        event for task in getattr(checkpoint, "tasks", ()) or ()
        if getattr(task, "result", None) is None
        for event in getattr(task, "interrupts", ()) or ()
    ]


def _resolve_agent_interrupt(agent_state) -> Any | None:
    events = _pending_interrupts(agent_state)
    return events[0] if events else None


async def check_agent_interrupt_handler(
    *,
    checkpoint: StateSnapshot,
    runtime_metadata,
    chunk_iterator,
    context,
) -> AsyncIterator[dict[str, Any]]:
    events = _pending_interrupts(checkpoint)
    waits = []
    previous = (runtime_metadata.get("cooperation_resume") or {}).get("groups", [])
    deadlines = {item["id"]: item.get("deadline") for item in previous}
    for event in events:
        value = getattr(event, "value", None)
        if isinstance(value, dict) and value.get("name") in {"wait_for_turns", "wait_for_inputs", "wait_sessions"}:
            waits.append({
                "id": event.id,
                "tool_call_id": value.get("tool_call_id"),
                **{key: value[key] for key in ("input_ids", "turn_ids", "thread_ids", "after_cursor") if key in value},
                "deadline": deadlines.get(event.id) or value.get("deadline"),
                "mode": value["mode"],
            })
    if len(events) > 1 and len(waits) != len(events):
        raise ValueError("只有协作等待支持多个并行中断")
    if waits:
        yield chunk_iterator(status="waiting_for_turns", groups=waits)
        return
    if interrupt_value := _resolve_agent_interrupt(checkpoint):
        pending_interrupt = build_agent_interrupt_message(
            interrupt_value,
            thread_id=context.thread_id,
            run_id=context.run_id,
        )
        if interrupt_id := getattr(interrupt_value, "id", None):
            pending_interrupt["interrupt_id"] = str(interrupt_id)
        status = pending_interrupt.pop("status")
        runtime_metadata["interrupt"] = pending_interrupt
        yield chunk_iterator(
            status=status,
            pending_interrupt=pending_interrupt,
            runtime_metadata=runtime_metadata,
        )


def _require_audit_thread_owner(
    *,
    agent_session: AgentSession,
    runtime_metadata: dict,
    uid: str,
    thread_id: str,
) -> None:
    """校验运行元数据、请求参数和 AgentSession 的 Thread 归属一致。"""
    runtime_uid = str(runtime_metadata.get("uid") or "").strip()
    runtime_thread_id = str(runtime_metadata.get("thread_id") or "").strip()
    if runtime_uid != str(uid) or runtime_thread_id != str(thread_id):
        raise ValueError("消息审计的 runtime uid/thread_id 与当前请求不一致")
    if (
        str(agent_session.uid) != str(uid)
        or str(agent_session.thread_id) != str(thread_id)
        or agent_session.deleted_at is not None
    ):
        raise ValueError("消息审计只能处理属于当前用户的 thread_id")


def _build_message_audit_collector(
    runtime_metadata: dict,
    *,
    thread_id: str,
    uid: str,
    agent_session: AgentSession,
) -> MessageAuditCollector | None:
    """仅为具备完整 AgentRun 因果归属的 Worker 流创建消息审计器。"""
    _require_audit_thread_owner(
        agent_session=agent_session,
        runtime_metadata=runtime_metadata,
        uid=uid,
        thread_id=thread_id,
    )
    run_id = str(runtime_metadata.get("run_id") or "").strip()
    request_id = str(runtime_metadata.get("request_id") or "").strip()
    worker_id = str(runtime_metadata.get("worker_id") or "").strip()
    if not run_id or not request_id or not worker_id:
        return None
    return MessageAuditCollector(
        uid=uid,
        run_id=run_id,
        request_id=request_id,
        thread_id=thread_id,
        worker_id=worker_id,
    )


async def _persist_agent_state(run_id: str, worker_id: str, state: AgentStateDTO) -> None:
    async with postgres_manager.get_async_session_context() as session:
        run = await AgentRunRepository(session).lock_for_output_update(
            run_id, worker_id=worker_id,
        )
        await AgentMessageRepository(session).save_agent_state(run=run, state=state)
        await session.commit()


async def _save_partial_stream_checkpoint(
    *,
    db: AsyncSession,
    graph: CompiledStateGraph,
    context: BaseContext,
    result: AgentStreamResult,
    worker_id: str,
) -> None:
    """流异常或取消时，优先使用已收到的快照保存部分输出。"""
    checkpoint = result.checkpoint
    if checkpoint is None:
        try:
            checkpoint = await graph.aget_state(build_agent_input_config(context))
        except Exception:
            # 图不可用时，调用方仍可用已收到的正文执行带租约校验的部分保存。
            logger.exception("读取中断快照失败，继续保存部分输出 run_id=%s", context.run_id)
            return
    await save_message_from_langgraph_state(
        thread_id=context.thread_id, run_id=context.run_id, worker_id=worker_id,
        context=context, checkpoint=checkpoint, db=db, partial_only=True, rejected_calls=result.rejected_calls,
    )


@asynccontextmanager
async def _scoped_session(
    db: AsyncSession | None = None,
) -> AsyncGenerator[AsyncSession]:
    """若调用方显式传入 session 则直接复用；否则创建并在用完后立即释放短会话。"""
    if db is not None:
        yield db
    else:
        async with postgres_manager.get_async_session_context() as session:
            yield session


_CONTROL_TYPES = {
    "ask_human": EventType.INTERACTION_REQUIRED,
    "waiting_for_turns": EventType.WAITING,
    "finished": EventType.COMPLETED,
    "error": EventType.FAILED,
}


def _build_stream_event(runtime: dict, thread_id: str, **event: Any) -> dict[str, Any]:
    """保留显式类型。检查点结算和异常信号额外带有 Worker 所需的状态。"""
    if "type" not in event:
        event["type"] = _CONTROL_TYPES[event["status"]]
    return {**event, "request_id": runtime.get("request_id"), "thread_id": thread_id}


async def _finish_checkpoint(
    *, db, result: AgentStreamResult, thread_id, context, runtime_metadata, make_event,
    on_settled: Callable[[TurnSettlement], None] | None,
) -> AsyncIterator[dict[str, Any]]:
    checkpoint = result.final_checkpoint()
    chunks = [
        chunk async for chunk in check_agent_interrupt_handler(
            checkpoint=checkpoint, runtime_metadata=runtime_metadata, chunk_iterator=make_event, context=context,
        )
    ]
    try:
        async with _scoped_session(db) as session:
            receipt = await save_message_from_langgraph_state(
                thread_id=thread_id, run_id=runtime_metadata["run_id"], worker_id=runtime_metadata["worker_id"],
                context=context, checkpoint=checkpoint, db=session, interrupt_chunks=chunks, rejected_calls=result.rejected_calls,
            )
    except Exception:
        logger.exception("最终输出与执行段结算失败 run_id=%s thread_id=%s", log_identifier(runtime_metadata.get("run_id")), log_identifier(thread_id))
        yield make_event(status="error", error="最终输出持久化或绑定失败", error_type="output_persistence_error")
        return

    if on_settled is not None and receipt is not None:
        on_settled(receipt)
    if chunks:
        for chunk in chunks:
            yield chunk
    else:
        yield make_event(status="finished", stop_reason=None, runtime_metadata=runtime_metadata)


async def stream_agent_response(
    *,
    agent_slug: str,
    thread_id: str,
    runtime_metadata: dict,
    thread_input_message: AgentInputMsg,
    current_user: User,
    db: AsyncSession | None = None,
    on_settled: Callable[[TurnSettlement], None] | None = None,
) -> AsyncGenerator[dict[str, Any]]:
    """按 Run 中保存的上下文配置和 Worker 的运行身份启动 Agent，快照不进入消息流。"""

    runtime_metadata = dict(runtime_metadata)
    run_id = runtime_metadata["run_id"]

    make_event = partial(_build_stream_event, runtime_metadata, thread_id)

    query = thread_input_message.content

    image_content = thread_input_message.image_content
    human_msg: HumanMessage = thread_input_message.langchain_msg
    async with _scoped_session(db) as session:
        agent_session, agent_item, agent_instance, agent_context = await _build_agent_runtime(
            agent_slug=agent_slug,
            user=current_user,
            thread_id=thread_id,
            db=session,
            run_type=runtime_metadata.get("run_type", "chat"),
            run_id=run_id,
            request_id=runtime_metadata["request_id"],
            created_by_run_id=runtime_metadata.get("created_by_run_id"),
            worker_id=runtime_metadata.get("worker_id", ""),
            config_snapshot=pop_config_snapshot(runtime_metadata),
        )
        file_ids = thread_input_message.msg_metadata.get("attachment_file_ids")
        if file_ids and getattr(agent_context, "workdir_path", None):
            paths = await materialize_attachments(
                session, uid=str(current_user.uid), user_id=current_user.id,
                message_id=int(runtime_metadata["trigger_message_id"]), file_ids=file_ids, workdir=agent_context.workdir_path,
            )
            note = "本次消息附件路径：" + "\n".join(paths)
            content = human_msg.content
            human_msg = human_msg.model_copy(update={"content": (
                content + "\n" + note if isinstance(content, str) else [*content, {"type": "text", "text": note}]
            )})
        runtime_metadata.update(
            {
                "query": query,
                "agent_slug": agent_item.slug,
                "thread_id": thread_id,
                "uid": current_user.uid,
                "has_image": bool(image_content),
            }
        )
    result = AgentStreamResult()
    # 执行期间每条消息/lifecycle 边界独立提交审计短事务。
    audit = _build_message_audit_collector(
        runtime_metadata,
        thread_id=thread_id,
        uid=current_user.uid,
        agent_session=agent_session,
    )

    graph = None
    try:
        if runtime_metadata.get("run_type", "chat") == "chat" and isinstance(query, str):
            agent_context.memory_query = query
        graph = await agent_instance.get_agent(agent_context)
        attachment_file_ids = thread_input_message.msg_metadata.get(
            "attachment_file_ids", []
        )
        langfuse_config = with_langfuse_config(
            user_id=str(current_user.uid),
            thread_id=thread_id,
            agent_id=str(agent_item.slug),
            user_message_id=str(
                runtime_metadata.get("trigger_message_id")
                or runtime_metadata["request_id"]
            ),
            message_type=thread_input_message.msg_type,
            attachment_count=len(attachment_file_ids),
            request_config={
                "run_id": run_id,
                "request_id": runtime_metadata["request_id"],
                "run_type": str(runtime_metadata.get("run_type") or "chat"),
            },
        )
        stream_events = agent_instance.stream_messages_with_event(
            [human_msg],
            runtime_context=agent_context,
            graph=graph,
            **langfuse_config,
        )
        async with aclosing(stream_events):
            async for chunk in process_agent_stream(
                stream_events,
                thread_id=thread_id,
                result=result,
                audit=audit,
                persist_state=partial(_persist_agent_state, run_id, runtime_metadata["worker_id"]),
            ):
                yield make_event(**chunk)

        async for event in _finish_checkpoint(
            db=db, result=result, thread_id=thread_id, context=agent_context,
            runtime_metadata=runtime_metadata, make_event=make_event, on_settled=on_settled,
        ):
            yield event
    except asyncio.CancelledError:
        # 取消由 Worker 收敛终态，这里先把已经流出的部分输出落库。
        logger.warning("Agent stream 已取消，保存部分输出 run_id=%s thread_id=%s", log_identifier(run_id), log_identifier(thread_id))
        full_msg = result.partial_message()
        async with postgres_manager.get_async_session_context() as new_db:
            if graph is not None:
                await _save_partial_stream_checkpoint(
                    db=new_db, graph=graph, context=agent_context, result=result,
                    worker_id=runtime_metadata["worker_id"],
                )
            await save_partial_message(
                AgentMessageRepository(new_db),
                thread_id,
                uid=current_user.uid,
                full_msg=full_msg,
                operation_id=audit.last_model_operation_id if audit else None,
                error_message="对话已中断",
                error_type="interrupted",
                run_id=run_id,
                request_id=runtime_metadata.get("request_id"),
                worker_id=runtime_metadata["worker_id"],
            )
        raise

    except Exception as e:
        logger.exception("Error streaming messages run_id=%s thread_id=%s", log_identifier(run_id), log_identifier(thread_id))

        error_msg = f"Error streaming messages: {e}"
        error_type = "unexpected_error"
        full_msg = result.partial_message()

        async with postgres_manager.get_async_session_context() as new_db:
            if graph is not None:
                await _save_partial_stream_checkpoint(
                    db=new_db, graph=graph, context=agent_context, result=result,
                    worker_id=runtime_metadata["worker_id"],
                )
            await save_partial_message(
                AgentMessageRepository(new_db),
                thread_id,
                uid=current_user.uid,
                full_msg=full_msg,
                operation_id=audit.last_model_operation_id if audit else None,
                error_message=error_msg,
                error_type=error_type,
                run_id=run_id,
                request_id=runtime_metadata.get("request_id"),
                worker_id=runtime_metadata["worker_id"],
            )

        yield make_event(
            status="error",
            error=error_msg,
            error_type=error_type,
        )
        return


async def resume_agent_response(
    *,
    resume_input: dict[str, str | bool],
    thread_id: str,
    runtime_metadata: dict,
    current_user: User,
    db: AsyncSession | None = None,
    on_settled: Callable[[TurnSettlement], None] | None = None,
) -> AsyncGenerator[dict[str, Any]]:
    runtime_metadata = dict(runtime_metadata or {})
    run_id = runtime_metadata.get("run_id")
    result = AgentStreamResult()
    graph = agent_context = audit = None

    make_event = partial(_build_stream_event, runtime_metadata, thread_id)

    try:
        if not thread_id or not run_id or not runtime_metadata.get("request_id"):
            raise ValueError("Resume Run 缺少 thread_id、run_id 或 request_id")
        if not isinstance(resume_input, dict) or not resume_input:
            raise ValueError("Resume Run 缺少回答字典")
        async with _scoped_session(db) as session:
            agent_session, agent_item, agent_instance, agent_context = await _build_agent_runtime(
                agent_slug=runtime_metadata.get("agent_slug"),
                user=current_user,
                thread_id=thread_id,
                db=session,
                run_type="resume",
                created_by_run_id=runtime_metadata.get("created_by_run_id"),
                run_id=run_id,
                request_id=runtime_metadata["request_id"],
                worker_id=runtime_metadata.get("worker_id", ""),
                config_snapshot=pop_config_snapshot(runtime_metadata),
            )
        audit = _build_message_audit_collector(
            runtime_metadata,
            thread_id=thread_id,
            uid=current_user.uid,
            agent_session=agent_session,
        )
        runtime_metadata.update({"thread_id": thread_id, "uid": current_user.uid})
        graph = await agent_instance.get_agent(agent_context)
        checkpoint = await graph.aget_state(build_agent_input_config(agent_context))
        pending = _resolve_agent_interrupt(checkpoint)
        if pending is None:
            raise ValueError("当前 checkpoint 没有待恢复中断")
        expected_id = runtime_metadata.get("waitpoint_id")
        if expected_id and (len(_pending_interrupts(checkpoint)) != 1 or getattr(pending, "id", None) != expected_id):
            graph = None  # 等待点不匹配，不能把旧图消息持久化到本段。
            raise ValueError("当前 checkpoint 的人工等待点已变化")
        wait = runtime_metadata.get("cooperation_resume") or runtime_metadata.get("turn_wait")
        if wait and {item["id"] for item in wait["groups"]} != {event.id for event in _pending_interrupts(checkpoint)}:
            graph = None
            raise ValueError("当前 checkpoint 的协作等待点已变化")
        langfuse_config = with_langfuse_config(
            user_id=str(current_user.uid),
            thread_id=thread_id,
            agent_id=str(agent_item.slug),
            user_message_id=str(runtime_metadata["request_id"]),
            message_type="resume",
            attachment_count=0,
            request_config={
                "run_id": run_id,
                "request_id": runtime_metadata["request_id"],
                "run_type": "resume",
            },
        )
        resume = resume_decisions(pending, resume_input, image_model=getattr(agent_context, "image_model", None))
        result.rejected_calls = rejected_tool_calls(pending, resume, checkpoint)
        if audit is not None:
            await audit.bind_resume(getattr(checkpoint, "values", {}).get("messages", []))
        stream_events = agent_instance.stream_message_by_resume(
            Command(resume=resume),
            runtime_context=agent_context,
            graph=graph,
            **langfuse_config,
        )
        async with aclosing(stream_events):
            async for chunk in process_agent_stream(
                stream_events,
                thread_id=thread_id,
                result=result,
                audit=audit,
                persist_state=partial(_persist_agent_state, run_id, runtime_metadata["worker_id"]),
            ):
                yield make_event(**chunk)

        async for event in _finish_checkpoint(
            db=db, result=result, thread_id=thread_id, context=agent_context,
            runtime_metadata=runtime_metadata, make_event=make_event, on_settled=on_settled,
        ):
            yield event
    except asyncio.CancelledError:
        logger.warning("Agent Resume stream 已取消，保存部分输出 run_id=%s thread_id=%s", log_identifier(run_id), log_identifier(thread_id))
        async with postgres_manager.get_async_session_context() as new_db:
            if graph is not None:
                await _save_partial_stream_checkpoint(
                    db=new_db, graph=graph, context=agent_context, result=result,
                    worker_id=runtime_metadata["worker_id"],
                )
            await save_partial_message(
                AgentMessageRepository(new_db),
                thread_id,
                uid=current_user.uid,
                full_msg=result.partial_message(),
                operation_id=audit.last_model_operation_id if audit else None,
                error_message="对话恢复已中断",
                error_type="interrupted",
                run_id=run_id,
                request_id=runtime_metadata.get("request_id"),
                worker_id=runtime_metadata["worker_id"],
            )
        raise

    except Exception as exc:
        logger.exception("Error during resume run_id=%s thread_id=%s", log_identifier(run_id), log_identifier(thread_id))

        async with postgres_manager.get_async_session_context() as new_db:
            if graph is not None:
                await _save_partial_stream_checkpoint(
                    db=new_db, graph=graph, context=agent_context, result=result,
                    worker_id=runtime_metadata["worker_id"],
                )
            await save_partial_message(
                AgentMessageRepository(new_db),
                thread_id,
                uid=current_user.uid,
                full_msg=result.partial_message(),
                operation_id=audit.last_model_operation_id if audit else None,
                error_message=f"Error during resume: {exc}",
                error_type="resume_error",
                run_id=run_id,
                request_id=runtime_metadata.get("request_id"),
                worker_id=runtime_metadata["worker_id"],
            )
        yield make_event(
            status="error",
            error=f"Error during resume: {exc}",
            error_type="resume_error",
        )
        return
