from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentRunRequest, AgentSession, Message, User
from backend.infrastructure.database.session import session_context
from backend.services.agent_service.collaboration.runtime import resume_user_queue
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution.queue_control import get_thread_queue_state, is_steerable_run
from backend.services.agent_service.execution.scheduler import dispatch_head_in_transaction, enqueue_committed_run
from backend.services.agent_service.repositories import AgentRunRepository, AgentRunRequestQueueRepository, AgentRunRequestRepository, AgentSessionRepository
from backend.services.agent_service.repositories.cooperation_runtime import lock_input_queue
from backend.services.agent_service.repositories.input_receipt import AgentInputReceiptRepository
from backend.services.agent_service.schemas import (
    AgentRunRequestViewResponse,
    QueuedAgentRunResponse,
    ThreadQueueSnapshotResponse,
)
from backend.services.agent_service.session_urls import input_events_url, run_events_url

REQUEST_TERMINAL_STATUSES = frozenset({"cancelled", "rejected", "failed"})
REQUEST_SSE_POLL_INTERVAL_SECONDS = 0.5
REQUEST_SSE_HEARTBEAT_SECONDS = 15.0
REQUEST_SSE_MAX_SECONDS = 30 * 60.0


def _build_request_view(
    request: AgentRunRequest,
    *,
    content: str = "",
    queue_position: int | None = None,
) -> AgentRunRequestViewResponse:
    status = str(request.status)
    request_id = str(request.request_id)
    thread_id = str(request.thread_id)
    run_id = (
        str(request.dispatched_run_id)
        if request.dispatched_run_id is not None
        else None
    )
    config = dict(request.agent_request_config or {})
    return AgentRunRequestViewResponse(
        request_id=request_id,
        thread_id=thread_id,
        agent_id=str(request.agent_id),
        dispatch_policy=str(request.dispatch_policy),
        status=status,
        queue_seq=request.queue_seq,
        queue_position=queue_position if status == "queued" else None,
        model_spec=config.get("model_spec"),
        content=content,
        run_id=run_id,
        stream_url=(
            run_events_url(thread_id, run_id)
            if run_id is not None
            else None
        ),
        request_events_url=(
            input_events_url(thread_id, request_id)
            if status == "queued"
            else None
        ),
        error=str(request.error) if request.error is not None else None,
        created_at=request.created_at,
        dispatched_at=request.dispatched_at,
        updated_at=request.updated_at or request.created_at,
    )


async def get_request_view(
    *,
    db: AsyncSession,
    uid: str,
    request_id: str,
) -> AgentRunRequestViewResponse | None:
    """按 request_id 查询单条请求视图（含 uid 归属校验）。"""
    request = await AgentRunRequestRepository(db).get_run_request_by_request_id(
        request_id
    )
    if request is None or str(request.uid) != uid:
        return None
    message = await db.get(Message, int(request.trigger_message_id))
    content = str(message.content) if message is not None else ""
    queue_position = (
        await AgentRunRequestQueueRepository(db).get_queue_position_for(request)
        if str(request.status) == "queued"
        else None
    )
    return _build_request_view(request, content=content, queue_position=queue_position)


async def get_thread_queue_snapshot(
    *,
    db: AsyncSession,
    uid: str,
    thread_id: str,
) -> ThreadQueueSnapshotResponse:
    """读取会话当前等待区请求列表与队列状态投影。"""
    agent_session = await AgentSessionRepository(
        db
    ).get_agent_session_by_thread_id_for_user(thread_id=thread_id, user_id=uid)
    if agent_session is None:
        raise LookupError("当前会话不存在或已删除")

    queue_repo = AgentRunRequestQueueRepository(db)
    items = await queue_repo.list_queued_for_thread(thread_id, uid=uid)
    requests = [
        _build_request_view(
            item,
            content=(
                str(item.trigger_message.content)
                if item.trigger_message is not None
                else ""
            ),
            queue_position=position,
        )
        for position, item in enumerate(items, start=1)
    ]
    queue = await get_thread_queue_state(
        db=db,
        uid=uid,
        thread_id=thread_id,
        head=items[0] if items else None,
        queue_paused=agent_session.queue_paused,
        head_loaded=True,
    )
    return ThreadQueueSnapshotResponse(requests=requests, queue=queue)


async def continue_thread_queue(
    *,
    db: AsyncSession,
    current_user: User,
    idempotency_key: str | None = None,
    thread_id: str,
) -> AgentRun:
    """在会话行锁内确认队列处于 paused，按队头顺序恢复派发并投入 ARQ。"""
    uid = str(current_user.uid)
    run: AgentRun | None = None
    last_poison_error: str | None = None
    try:
        agent_session, tree = await lock_input_queue(db, uid, thread_id)
        receipt, replay = await AgentInputReceiptRepository(db).accept_locked(
            uid, thread_id, idempotency_key, "queue.continue", {},
        )
        if replay:
            run = await AgentRunRepository(db).get_user_run(run_id=receipt.run_id, uid=uid, thread_id=thread_id)
            if run is None:
                raise AgentRunConflictError("该回执对应的执行已不存在")
            await db.commit()
            return run

        queue_repo = AgentRunRequestQueueRepository(db)
        head = await queue_repo.peek_queue_head_for_thread(thread_id)
        if head is None:
            raise AgentRunConflictError("等待区为空")

        state = await get_thread_queue_state(
            db=db,
            uid=uid,
            thread_id=thread_id,
            head=head,
            head_loaded=True,
            queue_paused=agent_session.queue_paused,
        )
        if state.status == "running":
            raise AgentRunConflictError("当前会话有正在执行的任务")
        if state.status == "interrupted":
            raise AgentRunConflictError("当前会话有待回答的问题")
        if state.status != "paused":
            raise AgentRunConflictError("当前队列不需要人工继续")

        await resume_user_queue(db, agent_session, tree)
        run, last_poison_error = await dispatch_head_in_transaction(
            db=db,
            agent_session=agent_session,
            allow_paused=True,
        )
        if receipt is not None and run is not None:
            receipt.input_id, receipt.run_id, receipt.turn_id = run.request_id, run.id, run.turn_id
            db.add(receipt)
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    if run is None:
        if last_poison_error is not None:
            raise ValueError(last_poison_error)
        raise AgentRunConflictError("当前队列状态已变化")
    return await enqueue_committed_run(db, run)


async def _require_owned_request_with_thread_lock(
    *,
    db: AsyncSession,
    uid: str,
    request_id: str,
) -> tuple[
    AgentRunRequestQueueRepository,
    AgentRunRepository,
    AgentSession,
    AgentRunRequest,
]:
    """校验等待区请求归属后持 AgentSession FOR UPDATE 行锁复查最新状态。"""
    agent_run_request_repo = AgentRunRequestRepository(db)
    queue_repo = AgentRunRequestQueueRepository(db)
    agent_session_repo = AgentSessionRepository(db)
    run_repo = AgentRunRepository(db)
    initial = await agent_run_request_repo.get_run_request_by_request_id(request_id)
    if initial is None or str(initial.uid) != uid:
        raise LookupError("等待区请求不存在")
    agent_session = await agent_session_repo.get_agent_session_by_thread_id_for_user(
        thread_id=str(initial.thread_id),
        user_id=uid,
        for_update=True,
    )
    if agent_session is None:
        raise LookupError("当前会话不存在或已删除")
    request = await agent_run_request_repo.lock_run_request_by_request_id(request_id)
    if request is None or str(request.uid) != uid:
        raise LookupError("等待区请求不存在")
    return queue_repo, run_repo, agent_session, request


async def _raise_dispatched_conflict(
    run_repo: AgentRunRepository, request: AgentRunRequest
) -> None:
    run_id = (
        str(request.dispatched_run_id)
        if request.dispatched_run_id is not None
        else None
    )
    if run_id is None:
        existing_run = await run_repo.get_run_by_request_id(str(request.request_id))
        run_id = str(existing_run.id) if existing_run is not None else None
    raise AgentRunConflictError("请求已开始执行", run_id=run_id)


async def cancel_queued_request(
    *,
    db: AsyncSession,
    current_user: User,
    idempotency_key: str | None = None,
    request_id: str,
) -> dict[str, str]:
    """在会话行锁下软取消等待区请求；进行中的 steer 在活跃 Run 结束前禁止取消。"""
    uid = str(current_user.uid)
    promoted_run: AgentRun | None = None
    try:
        queue_repo, run_repo, agent_session, request = (
            await _require_owned_request_with_thread_lock(
                db=db,
                uid=uid,
                request_id=request_id,
            )
        )
        receipt, replay = await AgentInputReceiptRepository(db).accept_locked(
            uid, agent_session.thread_id, idempotency_key, "input.cancel", {"input_id": request_id},
        )
        if replay:
            response = receipt.response
            await db.commit()
            return response
        status = str(request.status)
        if status in REQUEST_TERMINAL_STATUSES:
            if receipt is not None:
                receipt.input_id, receipt.response = request_id, {"request_id": request_id, "status": status}
                db.add(receipt)
            await db.commit()
            return {"request_id": str(request.request_id), "status": status}
        if status == "dispatched":
            await _raise_dispatched_conflict(run_repo, request)

        if str(request.dispatch_policy) == "steer":
            active_run = await run_repo.get_latest_active_for_thread(
                uid=uid, thread_id=str(request.thread_id)
            )
            if active_run is not None:
                raise AgentRunConflictError(
                    "转向请求已等待当前运行结束，暂时不能取消"
                )

        cancelled = await queue_repo.cancel_queued_request(request_id, uid=uid)
        if cancelled is None:
            await _raise_dispatched_conflict(run_repo, request)

        if agent_session.queue_paused and await queue_repo.peek_queue_head_for_thread(agent_session.thread_id) is None:
            agent_session.queue_paused = False
        # 若取消的是阻塞 paused 队列的旧队头，且新队头满足 ready，则顺势派发。
        promoted_run, _ = await dispatch_head_in_transaction(
            db=db,
            agent_session=agent_session,
            allow_paused=False,
        )
        response = {"request_id": str(cancelled.request_id), "status": "cancelled"}
        if receipt is not None:
            receipt.input_id, receipt.response = request_id, response
            db.add(receipt)
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    if promoted_run is not None:
        await enqueue_committed_run(db, promoted_run)
    return response


async def steer_queued_request(
    *,
    db: AsyncSession,
    current_user: User,
    idempotency_key: str | None = None,
    request_id: str,
) -> QueuedAgentRunResponse:
    """在会话行锁下将普通排队请求升级为 steer，仅允许在运行中的 chat Run 期间执行。"""
    uid = str(current_user.uid)
    try:
        queue_repo, run_repo, agent_session, request = (
            await _require_owned_request_with_thread_lock(
                db=db,
                uid=uid,
                request_id=request_id,
            )
        )
        receipt, replay = await AgentInputReceiptRepository(db).accept_locked(
            uid, agent_session.thread_id, idempotency_key, "input.promote", {"input_id": request_id},
        )
        if replay:
            result = QueuedAgentRunResponse.model_validate(receipt.response)
            await db.commit()
            return result
        status = str(request.status)
        if status == "dispatched":
            await _raise_dispatched_conflict(run_repo, request)
        if status != "queued":
            raise AgentRunConflictError("只有等待中的请求可以升级为转向")

        thread_id = str(request.thread_id)
        if (
            await run_repo.get_pending_interaction_run(uid=uid, thread_id=thread_id)
            is not None
        ):
            raise AgentRunConflictError("当前会话有待回答的问题")

        active_run = await run_repo.get_latest_active_for_thread(
            uid=uid, thread_id=thread_id
        )
        if str(request.dispatch_policy) == "steer":
            result = QueuedAgentRunResponse.from_request(
                request,
                active_run,
                queue_position=1,
            )
            if receipt is not None:
                receipt.input_id, receipt.response = request_id, result.model_dump()
                db.add(receipt)
            await db.commit()
            return result

        if str(request.dispatch_policy) != "enqueue":
            raise AgentRunConflictError("只有普通排队请求可以升级为转向")

        if not is_steerable_run(active_run):
            raise AgentRunConflictError("当前运行不支持转向")

        pending_steer = await queue_repo.get_pending_steer_for_thread(thread_id)
        if pending_steer is not None and str(pending_steer.request_id) != request_id:
            raise AgentRunConflictError("当前会话已有等待执行的转向请求")

        upgraded = await queue_repo.upgrade_queued_to_steer(request_id, uid=uid)
        if upgraded is None:
            await _raise_dispatched_conflict(run_repo, request)
        result = QueuedAgentRunResponse.from_request(
            upgraded,
            active_run,
            queue_position=1,
        )
        if receipt is not None:
            receipt.input_id, receipt.response = request_id, result.model_dump()
            db.add(receipt)
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise


def _format_request_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def stream_request_events(
    *,
    request_id: str,
    current_uid: str,
    poll_interval_seconds: float = REQUEST_SSE_POLL_INTERVAL_SECONDS,
    heartbeat_seconds: float = REQUEST_SSE_HEARTBEAT_SECONDS,
    max_connection_seconds: float = REQUEST_SSE_MAX_SECONDS,
) -> AsyncIterator[str]:
    """Request SSE：推送排队位置变化、派发后的 run_created 以及终态事件。"""
    started_at = time.monotonic()
    last_heartbeat_at = started_at
    last_position = -1

    try:
        while True:
            async with session_context() as db:
                request = await AgentRunRequestRepository(
                    db
                ).get_run_request_by_request_id(request_id)
                if request is None or str(request.uid) != current_uid:
                    yield _format_request_sse(
                        "error",
                        {"request_id": request_id, "message": "等待区请求不存在"},
                    )
                    return

                status = str(request.status)
                thread_id = str(request.thread_id)
                if status == "dispatched":
                    run_id = (
                        str(request.dispatched_run_id)
                        if request.dispatched_run_id is not None
                        else None
                    )
                    if run_id is None:
                        existing_run = await AgentRunRepository(
                            db
                        ).get_run_by_request_id(request_id)
                        run_id = (
                            str(existing_run.id) if existing_run is not None else None
                        )
                    yield _format_request_sse(
                        "run_created",
                        {
                            "request_id": request_id,
                            "thread_id": thread_id,
                            "status": "dispatched",
                            "run_id": run_id,
                            "stream_url": (
                                run_events_url(thread_id, run_id)
                                if run_id is not None
                                else None
                            ),
                        },
                    )
                    return

                if status in REQUEST_TERMINAL_STATUSES:
                    payload: dict[str, Any] = {
                        "request_id": request_id,
                        "thread_id": thread_id,
                        "status": status,
                    }
                    if request.error is not None:
                        payload["error"] = str(request.error)
                    yield _format_request_sse(status, payload)
                    return

                position = await AgentRunRequestQueueRepository(
                    db
                ).get_queue_position_for(request)
                if position != last_position:
                    last_position = position
                    yield _format_request_sse(
                        "queued",
                        {
                            "request_id": request_id,
                            "thread_id": thread_id,
                            "status": "queued",
                            "position": position,
                        },
                    )

            now = time.monotonic()
            if now - last_heartbeat_at >= heartbeat_seconds:
                yield ": ping\n\n"
                last_heartbeat_at = now
            if now - started_at >= max_connection_seconds:
                return
            await asyncio.sleep(poll_interval_seconds)
    except asyncio.CancelledError:
        return
