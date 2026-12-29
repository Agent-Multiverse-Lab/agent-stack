from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentInput, AgentInputReceipt, AgentRun, AgentSession, User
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
from backend.services.agent_service.execution.scheduler import dispatch_accepted_input, dispatch_head_in_transaction, enqueue_committed_run
from backend.services.agent_service.repositories import AgentInputQueueRepository, AgentInputRepository, AgentRepository, AgentRunRepository, AgentSessionRepository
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


async def _accept_input(
    *,
    db: AsyncSession,
    agent_session: AgentSession,
    uid: str,
    agent_id: str,
    thread_id: str,
    request_id: str,
    query: str | None,
    request_metadata: dict[str, Any],
    model_spec: str | None = None,
    image_content: str | None,
    dispatch_policy: str,
    reject_without_dispatch: bool = False,
    reject_error: str | None = None,
) -> tuple[AgentInput, str | None]:
    """在会话锁内保存原始输入和运行配置，等待调度器消费。"""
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
    if "attachment_file_ids" in msg_metadata:
        msg_metadata["attachment_file_ids"] = file_ids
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
    queue_seq = None
    if not reject_without_dispatch:
        agent_session_metadata = dict(agent_session.agent_session_metadata or {})
        selected_model = (
            model_spec
            if (model_spec is not None and model_spec != "")
            else agent_session_metadata.get("model_spec")
        )
        resolved_model = await get_enabled_model(db, selected_model, category="chat")
        resolved_model_ref = resolved_model.model_ref
        queue_seq = await AgentInputQueueRepository(db).get_next_queue_seq(thread_id)

    request = await AgentInputRepository(db).create(
        request_id=request_id, uid=uid, thread_id=thread_id, agent_id=agent_id,
        message=input_message, dispatch_policy=dispatch_policy,
        agent_request_config={} if reject_without_dispatch else {"model_spec": resolved_model_ref, **selection},
        status="rejected" if reject_without_dispatch else "queued",
        queue_seq=queue_seq, error=reject_error,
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
    """在会话锁内接收输入和回执，另起事务消费队头。立即执行或拒绝的请求保留原子判定。"""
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
    inputs = AgentInputRepository(db)
    request_queue_repo = AgentInputQueueRepository(db)
    agent_run_repo = AgentRunRepository(db)
    copied_objects: list[tuple[str, str]] = []
    dispatched: AgentRun | None = None
    resume_queue = False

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

        item = await inputs.get_by_id(request_id)
        existing_run = await agent_run_repo.get_run_by_request_id(request_id)
        if receipt is not None and not replay and (item is not None or existing_run is not None):
            raise AgentRunConflictError("request_id 已被其他请求使用")
        if replay and item is None and existing_run is None:
            raise AgentRunConflictError("该回执对应的输入已不存在")
        for record in (item, existing_run):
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

        existing_input = item is not None
        if existing_input:
            if item.status == "rejected":
                await db.commit()
                return RejectedAgentRunResponse.from_request(item)
            if item.status == "cancelled":
                raise AgentRunConflictError("请求已从等待区取消")
            if item.status != "queued":
                raise AgentRunConflictError(item.error or "请求派发失败")
            await db.commit()
        else:
            active_run = await agent_run_repo.get_latest_active_for_thread(uid=uid, thread_id=thread_id)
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

            if user_input and not reject_without_dispatch:
                resume_queue = await resume_user_queue(db, agent_session, tree)
            item, resolved_model_ref = await _accept_input(
                db=db,
                agent_session=agent_session,
                uid=uid,
                agent_id=agent_id,
                thread_id=thread_id,
                request_id=request_id,
                query=query,
                request_metadata=request_metadata,
                model_spec=model_spec,
                image_content=image_content,
                dispatch_policy=dispatch_policy,
                reject_without_dispatch=reject_without_dispatch,
                reject_error=reject_error,
            )

            # reject 不允许排队，持锁完成立即派发或拒绝，避免其他调度器抢先消费。
            if dispatch_policy == "reject" and not reject_without_dispatch:
                dispatched, _ = await dispatch_head_in_transaction(
                    db=db, agent_session=agent_session, allow_paused=resume_queue,
                    expected_request_id=request_id, skip_model_check_request_id=request_id,
                )
                if dispatched is None:
                    await request_queue_repo.mark_rejected(request_id, error="当前会话有正在执行或排队中的任务")
                elif receipt is not None:
                    receipt.run_id, receipt.turn_id = dispatched.id, dispatched.turn_id
            # 只有接收成功的输入才迁移暂存附件，拒绝后仍可用原文件重试。
            if item.status != "rejected":
                _, copied_objects = await prepare_message_attachments(
                    db, user_id=user_id, thread_id=thread_id,
                    file_ids=item.msg_metadata.get("attachment_file_ids", []),
                )
            if dispatch_policy == "enqueue" or dispatched is not None:
                await _bind_agent_session_model(agent_session_repo, agent_session, resolved_model_ref)
            await db.commit()
    except IntegrityError:
        await db.rollback()
        await delete_copied_targets(copied_objects)
        if await inputs.get_by_id(request_id) is not None:
            await db.rollback()
            raise AgentRunConflictError("request_id 已被其他请求使用") from None
        raise
    except Exception:
        await db.rollback()
        await delete_copied_targets(copied_objects)
        raise

    if item.status == "rejected":
        return RejectedAgentRunResponse.from_request(item)
    await delete_copied_sources(copied_objects)
    if dispatched is not None:
        return await enqueue_committed_run(db, dispatched, enqueue_fn=enqueue_agent_run)
    return await _dispatch_accepted(db, item, receipt, allow_paused=resume_queue, replay=existing_input)


async def _dispatch_accepted(
    db: AsyncSession, item: AgentInput, receipt: AgentInputReceipt | None, *,
    allow_paused: bool = False, replay: bool = False,
) -> AgentRun | QueuedAgentRunResponse:
    """接收已提交。消费失败时仅回滚派发，原输入仍可由重试或队列巡检领取。"""
    try:
        dispatched = await dispatch_accepted_input(
            db, item, allow_paused=allow_paused, replay=replay,
        )
        if item.status == "dispatched":
            run = await db.get(AgentRun, item.dispatched_run_id)
            if run is None or run.request_id != item.request_id:
                raise AgentRunConflictError("输入与执行段归属不一致")
            if receipt is not None:
                receipt.run_id, receipt.turn_id = run.id, run.turn_id
            result = run
        elif item.status == "queued":
            active = dispatched or await AgentRunRepository(db).get_latest_active_for_thread(
                uid=item.uid, thread_id=item.thread_id,
            )
            result = QueuedAgentRunResponse.from_request(
                item, active, queue_position=await AgentInputQueueRepository(db).get_queue_position_for(item),
            )
        else:
            result = None
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    if dispatched is not None:
        delivered = await enqueue_committed_run(db, dispatched, enqueue_fn=enqueue_agent_run)
        if dispatched.request_id == item.request_id:
            return delivered
    if result is None:
        raise AgentRunConflictError(item.error or "输入已取消或派发失败")
    return result
