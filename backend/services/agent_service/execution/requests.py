from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentRunRequest, AgentSession, User
from backend.infrastructure.queue.agent_runs import enqueue_agent_run
from backend.services.agent_service.attachments import (
    attachment_file_ids,
    delete_copied_sources,
    delete_copied_targets,
    prepare_message_attachments,
)
from backend.services.agent_service.collaboration.runtime import resume_user_queue
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution.input_messages import build_agent_input_msg
from backend.services.agent_service.execution.queue_control import is_steerable_run
from backend.services.agent_service.execution.scheduler import dispatch_head_in_transaction, enqueue_committed_run
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRepository, AgentRunRepository, AgentRunRequestQueueRepository, AgentRunRequestRepository, AgentSessionRepository, MessageAttachmentRepository
from backend.services.agent_service.repositories.cooperation_runtime import lock_input_queue, require_tree_running
from backend.services.agent_service.repositories.input_receipt import AgentInputReceiptRepository
from backend.services.agent_service.schemas import QueuedAgentRunResponse, RejectedAgentRunResponse
from backend.services.agent_service.sessions.access import dialog_run_type
from backend.services.extension_service.skills.package import SLUG
from backend.services.model_service import get_enabled_model
from backend.services.workspace_service import require_workdir


@dataclass(slots=True, kw_only=True)
class SubmitAgentRunRequestInput:
    """提交 Agent Run Request 的 Service 层输入。"""

    agent_id: str
    thread_id: str
    origin: Literal["user", "schedule"] = "user"
    idempotency_key: str | None = None
    query: str | None = None
    request_metadata: dict[str, Any] = field(default_factory=dict)
    model_spec: str | None = None
    image_content: str | None = None
    dispatch_policy: Literal["enqueue", "reject", "steer"] = "enqueue"


def _skill_selection(metadata: dict[str, Any]) -> dict[str, list[str]]:
    """只持久化选择意图。缺省使用当前 Agent 的可用清单，空列表关闭披露。"""
    selection = {}
    for key in ("skills", "preload_skills"):
        if key not in metadata:
            continue
        values = metadata[key]
        if not isinstance(values, list) or any(
            not isinstance(slug, str) or len(slug) > 64 or not SLUG.fullmatch(slug) for slug in values
        ):
            raise ValueError(f"request_metadata.{key} 必须是 Skill 标识列表")
        selection[key] = list(dict.fromkeys(values))
    return selection


async def create_agent_run_request(
    *,
    db: AsyncSession,
    agent_session: AgentSession,
    uid: str,
    user_id: int,
    agent_id: str,
    thread_id: str,
    request_id: str,
    query: str | None,
    request_metadata: dict[str, Any],
    model_spec: str | None = None,
    image_content: str | None,
    dispatch_policy: str,
    active_run: AgentRun | None = None,
    copied_objects: list[tuple[str, str]],
    reject_without_dispatch: bool = False,
    reject_error: str | None = None,
) -> tuple[AgentRunRequest, str | None]:
    """在会话行锁事务内校验输入、准备消息与附件，并以 queued 或 rejected 落库。"""
    if model_spec is not None and model_spec != "" and not isinstance(model_spec, str):
        raise ValueError("所选模型必须是字符串")
    selection: dict[str, Any] = _skill_selection(request_metadata)
    if "tool_approval_mode" in request_metadata:
        mode = request_metadata["tool_approval_mode"]
        if mode not in ("default", "always_trust") or dispatch_policy == "steer":
            raise ValueError("请在新一轮输入中选择有效的工具审批模式")
        selection["tool_approval_mode"] = mode
    msg_metadata = {
        key: value
        for key, value in request_metadata.items()
        if key not in {"type", "request_id", "resume", *selection}
    }
    file_ids = attachment_file_ids(msg_metadata)
    input_message = build_agent_input_msg(
        query=query or "",
        image_content=image_content,
        msg_metadata=msg_metadata,
    )
    agent = await AgentRepository(db).get_by_slug_for_run_type(
        slug=agent_id, run_type=await dialog_run_type(db, agent_session)
    )
    if agent is None:
        raise LookupError("智能体不存在或已停用")

    resolved_model_ref: str | None = None
    attachments = []
    if not reject_without_dispatch:
        agent_session_metadata = dict(agent_session.agent_session_metadata or {})
        selected_model = (
            model_spec
            if (model_spec is not None and model_spec != "")
            else agent_session_metadata.get("model_spec")
        )
        resolved_model = await get_enabled_model(db, selected_model, category="chat")
        resolved_model_ref = resolved_model.model_ref
        attachments, new_copied = await prepare_message_attachments(
            db, user_id=user_id, thread_id=thread_id, file_ids=file_ids
        )
        copied_objects.extend(new_copied)

    message = await AgentMessageRepository(db).create_agent_input_message(
        agent_session_id=int(agent_session.id),
        content=input_message.content,
        image_content=input_message.image_content,
        message_type=input_message.msg_type,
        request_id=request_id,
        msg_metadata=input_message.msg_metadata,
    )
    if reject_without_dispatch:
        message.status = "rejected"
        request = await AgentRunRequestRepository(db).create_agent_run_request(
            request_id=request_id,
            uid=uid,
            thread_id=thread_id,
            agent_id=agent_id,
            trigger_message_id=int(message.id),
            dispatch_policy=dispatch_policy,
            agent_request_config={},
            status="rejected",
            queue_seq=None,
            error=reject_error,
        )
        return request, None

    await MessageAttachmentRepository(db).create_links(
        message_id=int(message.id), attachments=attachments
    )
    message.status = "queued"
    queue_seq = await AgentRunRequestQueueRepository(db).get_next_queue_seq(thread_id)
    request = await AgentRunRequestRepository(db).create_agent_run_request(
        request_id=request_id,
        uid=uid,
        thread_id=thread_id,
        agent_id=agent_id,
        trigger_message_id=int(message.id),
        dispatch_policy=dispatch_policy,
        agent_request_config={"model_spec": resolved_model_ref, **selection},
        status="queued",
        queue_seq=queue_seq,
    )
    return request, resolved_model_ref


async def _bind_agent_session_model(
    agent_session_repo: AgentSessionRepository,
    agent_session: AgentSession,
    model_ref: str | None,
) -> None:
    if not model_ref:
        return
    agent_session_metadata = dict(agent_session.agent_session_metadata or {})
    if agent_session_metadata.get("model_spec") != model_ref:
        agent_session_metadata["model_spec"] = model_ref
        await agent_session_repo.update_agent_session(
            agent_session,
            title=agent_session.title,
            agent_session_metadata=agent_session_metadata,
        )


async def submit_agent_run_request(
    *,
    db: AsyncSession,
    current_user: User,
    request_input: SubmitAgentRunRequestInput,
) -> AgentRun | QueuedAgentRunResponse | RejectedAgentRunResponse:
    """持会话锁统一先入队再尝试队头派发，提交后才投递 ARQ。"""
    query = request_input.query
    agent_id = request_input.agent_id
    thread_id = request_input.thread_id
    request_metadata = request_input.request_metadata
    model_spec = request_input.model_spec
    image_content = request_input.image_content
    dispatch_policy = request_input.dispatch_policy

    if not thread_id:
        raise ValueError("会话 ID 不能为空")
    if {"model", "model_spec"} & request_metadata.keys():
        raise ValueError("模型标识必须通过顶层 model_spec 提交")
    if request_metadata.get("type", "chat") != "chat":
        raise ValueError("普通创建接口要求 request_metadata.type 为 chat")
    if dispatch_policy not in {"enqueue", "reject", "steer"}:
        raise ValueError("无效的分发策略")

    uid, user_id = str(current_user.uid), int(current_user.id)
    request_id = str(request_metadata.get("request_id") or uuid.uuid4())
    agent_session_repo = AgentSessionRepository(db)
    agent_run_request_repo = AgentRunRequestRepository(db)
    request_queue_repo = AgentRunRequestQueueRepository(db)
    agent_run_repo = AgentRunRepository(db)
    copied_objects: list[tuple[str, str]] = []
    dispatched_to_enqueue: AgentRun | None = None
    result: AgentRun | QueuedAgentRunResponse | RejectedAgentRunResponse

    try:
        user_input = request_input.origin == "user"
        agent_session, tree = await lock_input_queue(db, uid, thread_id, user_input=user_input)
        if agent_session.agent_id != agent_id:
            raise ValueError("当前会话未绑定所选智能体")

        receipt, replay = await AgentInputReceiptRepository(db).accept_locked(
            uid, thread_id, request_input.idempotency_key, "message",
            {"agent": agent_id, "query": query, "image": image_content, "metadata": request_metadata,
             "model": model_spec, "dispatch": dispatch_policy},
        )
        if receipt is not None:
            if replay:
                request_id = receipt.input_id
            else:
                receipt.input_id = request_id
                db.add(receipt)

        agent_run_request = await agent_run_request_repo.get_run_request_by_request_id(
            request_id
        )
        existing_run = await agent_run_repo.get_run_by_request_id(request_id)
        if receipt is not None and not replay and (agent_run_request is not None or existing_run is not None):
            raise AgentRunConflictError("request_id 已被其他请求使用")
        if replay and agent_run_request is None and existing_run is None:
            raise AgentRunConflictError("该回执对应的输入已不存在")
        for record in (agent_run_request, existing_run):
            if record is not None and (
                str(record.uid) != uid
                or str(record.thread_id) != thread_id
                or str(record.agent_id) != agent_id
            ):
                raise AgentRunConflictError("request_id 已被其他请求使用")
        if existing_run is not None:
            if existing_run.run_type != "chat":
                raise AgentRunConflictError("request_id 已被其他请求使用")
            await db.commit()
            return existing_run

        active_run = await agent_run_repo.get_latest_active_for_thread(
            uid=uid, thread_id=thread_id
        )
        if agent_run_request is not None:
            status = str(agent_run_request.status)
            if status == "queued":
                position = await request_queue_repo.get_queue_position_for(
                    agent_run_request
                )
                queued_view = QueuedAgentRunResponse.from_request(
                    agent_run_request,
                    active_run,
                    queue_position=position,
                )
                await db.commit()
                return queued_view
            if status == "rejected":
                rejected_view = RejectedAgentRunResponse.from_request(agent_run_request)
                await db.commit()
                return rejected_view
            if status == "cancelled":
                raise AgentRunConflictError("请求已从等待区取消")
            if status == "failed":
                raise AgentRunConflictError(agent_run_request.error or "请求派发失败")

        await require_workdir(uid, getattr(agent_session, "workdir_path", None))
        if not user_input:
            await require_tree_running(db, agent_session)
        if (
            await agent_run_repo.get_pending_interaction_run(
                uid=uid, thread_id=thread_id
            )
            is not None
        ):
            raise AgentRunConflictError("当前会话有待回答的问题")

        if active_run is not None and active_run.agent_status == "cancel_requested":
            raise AgentRunConflictError("当前轮次正在取消，请等待清理完成")
        existing_head = await request_queue_repo.peek_queue_head_for_thread(thread_id)
        if dispatch_policy == "steer":
            if not is_steerable_run(active_run):
                raise AgentRunConflictError("当前运行不支持转向")
            if active_run.turn_id:
                if model_spec is not None:
                    raise ValueError("转向输入继承当前执行段的模型，不能指定模型")
                model_spec = (active_run.run_metadata or {}).get("model_spec")
                if not model_spec:
                    raise AgentRunConflictError("当前执行段缺少模型配置")
            if (
                await request_queue_repo.get_pending_steer_for_thread(thread_id)
                is not None
            ):
                raise AgentRunConflictError("当前会话已有等待执行的转向请求")

        reject_without_dispatch = dispatch_policy == "reject" and (
            active_run is not None or existing_head is not None
        )
        reject_error = (
            "当前会话有正在执行或排队中的任务" if reject_without_dispatch else None
        )

        created_now = agent_run_request is None
        resume_queue = False
        if user_input and created_now and not reject_without_dispatch:
            resume_queue = await resume_user_queue(db, agent_session, tree)
        if created_now:
            agent_run_request, resolved_model_ref = await create_agent_run_request(
                db=db,
                agent_session=agent_session,
                uid=uid,
                user_id=user_id,
                agent_id=agent_id,
                thread_id=thread_id,
                request_id=request_id,
                query=query,
                request_metadata=request_metadata,
                model_spec=model_spec,
                image_content=image_content,
                dispatch_policy=dispatch_policy,
                active_run=active_run,
                copied_objects=copied_objects,
                reject_without_dispatch=reject_without_dispatch,
                reject_error=reject_error,
            )
        else:
            resolved_model_ref = dict(agent_run_request.agent_request_config or {}).get(
                "model_spec"
            )

        if reject_without_dispatch:
            result = RejectedAgentRunResponse.from_request(agent_run_request)
            await db.commit()
            return result

        if dispatch_policy == "enqueue":
            await _bind_agent_session_model(
                agent_session_repo, agent_session, resolved_model_ref
            )

        dispatched_run, _ = await dispatch_head_in_transaction(
            db=db,
            agent_session=agent_session,
            allow_paused=resume_queue,
            expected_request_id=request_id if dispatch_policy == "reject" else None,
            skip_model_check_request_id=request_id if created_now else None,
        )
        if dispatched_run is not None and str(dispatched_run.request_id) == request_id:
            if dispatch_policy == "reject":
                await _bind_agent_session_model(
                    agent_session_repo, agent_session, resolved_model_ref
                )
            if receipt is not None:
                receipt.run_id, receipt.turn_id = dispatched_run.id, dispatched_run.turn_id
            dispatched_to_enqueue = dispatched_run
            result = dispatched_run
        elif dispatch_policy == "reject":
            await request_queue_repo.mark_rejected(
                request_id, error="当前会话有正在执行或排队中的任务"
            )
            result = RejectedAgentRunResponse.from_request(agent_run_request)
        else:
            if dispatched_run is not None:
                dispatched_to_enqueue = dispatched_run
            position = await request_queue_repo.get_queue_position_for(
                agent_run_request
            )
            result = QueuedAgentRunResponse.from_request(
                agent_run_request,
                dispatched_run or active_run,
                queue_position=position,
            )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        await delete_copied_targets(copied_objects)
        agent_run_request_record = (
            await agent_run_request_repo.get_run_request_by_request_id(request_id)
        )
        if agent_run_request_record is not None:
            await db.rollback()
            raise AgentRunConflictError("request_id 已被其他请求使用") from None
        raise
    except Exception:
        await db.rollback()
        await delete_copied_targets(copied_objects)
        raise

    if isinstance(result, RejectedAgentRunResponse):
        await delete_copied_targets(copied_objects)
        return result

    await delete_copied_sources(copied_objects)
    if dispatched_to_enqueue is not None:
        enqueued_run = await enqueue_committed_run(
            db, dispatched_to_enqueue, enqueue_fn=enqueue_agent_run
        )
        if isinstance(result, AgentRun):
            return enqueued_run
    return result
