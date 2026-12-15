from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentRunRepository, AgentRunRequestQueueRepository, AgentRunRequestRepository, AgentSessionRepository
from backend.agents.services.turn_service import TurnService
from backend.api.entities.agent import (
    AgentRunRequestViewResponse,
    QueuedAgentRunResponse,
    QueueStateResponse,
    ThreadQueueSnapshotResponse,
)
from backend.database.models import AgentRun, AgentRunRequest, AgentSession, Message, User
from backend.database.session import session_context
from backend.exception import AgentRunConflictError
from backend.model import get_enabled_model
from backend.service.arq_queue_servcie import enqueue_agent_run
from backend.utils import logger

REQUEST_TERMINAL_STATUSES = frozenset({"cancelled", "rejected", "failed"})
REQUEST_SSE_POLL_INTERVAL_SECONDS = 0.5
REQUEST_SSE_HEARTBEAT_SECONDS = 15.0
REQUEST_SSE_MAX_SECONDS = 30 * 60.0


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def is_steerable_run(run: AgentRun | None) -> bool:
    """确认当前 Run 正在运行且为主会话 chat Run，允许被 steer 引导。"""
    return (
        run is not None
        and str(run.agent_status) == "running"
        and str(getattr(run, "run_type", "chat")) == "chat"
    )


async def should_end_run_for_steer(run_id: str) -> bool:
    """判断当前运行中的 chat Run 是否应在安全点让位给排队中的 steer 请求。"""
    async with session_context() as db:
        run = await AgentRunRepository(db).get_run(run_id)
        if not is_steerable_run(run):
            return False
        return await AgentRunRequestQueueRepository(db).has_queued_steer_for_thread(
            str(run.thread_id)
        )


async def get_thread_queue_state(
    *,
    db: AsyncSession,
    uid: str,
    thread_id: str,
    head: AgentRunRequest | None = None,
    head_loaded: bool = False,
    run_repo: AgentRunRepository | None = None,
    active_run: AgentRun | None = None,
    active_run_loaded: bool = False,
    pending_interaction: AgentRun | None = None,
    pending_interaction_loaded: bool = False,
) -> QueueStateResponse:
    """基于队头、活跃 Run、待回答中断与最新顶层 Run 实时派生队列五态。"""
    if not head_loaded:
        head = await AgentRunRequestQueueRepository(db).peek_queue_head_for_thread(
            thread_id
        )
    if head is None:
        return QueueStateResponse(status="idle")

    runs = run_repo or AgentRunRepository(db)
    if not active_run_loaded:
        active_run = await runs.get_latest_active_for_thread(
            uid=uid, thread_id=thread_id
        )
    if active_run is not None:
        return QueueStateResponse(status="running")

    if not pending_interaction_loaded:
        pending_interaction = await runs.get_pending_interaction_run(
            uid=uid, thread_id=thread_id
        )
    if pending_interaction is not None:
        return QueueStateResponse(
            status="interrupted",
            blocking_run_id=str(pending_interaction.id),
        )

    latest_run = await runs.get_latest_top_level_for_thread(
        uid=uid, thread_id=thread_id
    )
    if latest_run is not None and str(latest_run.agent_status) in {
        "failed",
        "cancelled",
    }:
        if latest_run.finished_at is None:
            raise RuntimeError(f"终态 Run 缺少 finished_at：{latest_run.id}")
        if _as_utc(head.created_at) <= _as_utc(latest_run.finished_at):
            return QueueStateResponse(
                status="paused",
                paused_reason=str(latest_run.agent_status),  # type: ignore[arg-type]
                blocking_run_id=str(latest_run.id),
                can_continue=True,
            )

    return QueueStateResponse(status="ready")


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
            f"/api/agent/runs/{run_id}/events?thread_id={thread_id}"
            if run_id is not None
            else None
        ),
        request_events_url=(
            f"/api/agent/runs/requests/{request_id}/events"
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
        head_loaded=True,
    )
    return ThreadQueueSnapshotResponse(requests=requests, queue=queue)


async def enqueue_committed_run(
    db: AsyncSession,
    run: AgentRun,
    *,
    enqueue_fn: Callable[[str], Awaitable[None]] | None = None,
) -> AgentRun:
    """在事务提交后投递 AgentRun 到 ARQ，入队失败时标记未认领 Run 为 failed。"""
    enqueue = enqueue_fn or enqueue_agent_run
    try:
        await enqueue(str(run.id))
    except Exception as exc:
        logger.exception("Agent Run 入队失败：run_id=%s", run.id)
        terminal = await AgentRunRepository(db).set_agent_terminal(
            str(run.id),
            status="failed",
            error=f"Agent Run 入队失败：{exc}",
            error_type=type(exc).__name__,
        )
        await db.commit()
        return terminal.run or run
    return run


def _is_active_run_unique_conflict(exc: IntegrityError) -> bool:
    orig = getattr(exc, "orig", None)
    cause = getattr(orig, "__cause__", None)
    constraint = getattr(orig, "constraint_name", None) or getattr(
        cause, "constraint_name", None
    )
    if constraint in {"uq_agent_run_one_executing_per_thread", "uq_agent_turn_one_open_per_session"}:
        return True
    detail = str(orig or exc)
    return "uq_agent_run_one_executing_per_thread" in detail or "uq_agent_turn_one_open_per_session" in detail or (
        "UNIQUE constraint failed" in detail and ("agent_run.thread_id" in detail or "agent_turn.agent_session_id" in detail)
    )


async def dispatch_request_to_run(
    db: AsyncSession,
    *,
    request: AgentRunRequest,
    agent_session: AgentSession,
    run_metadata: dict[str, Any],
    run_id: str | None = None,
) -> AgentRun | None:
    """在 savepoint 内将 AgentRunRequest 落库转换为 AgentRun，冲突时保留 queued。"""
    was_queued = str(request.status) == "queued"
    target_run_id = run_id or str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        async with db.begin_nested():
            run = await TurnService(db).start_turn(
                agent_session,
                run_id=target_run_id,
                agent_slug=str(request.agent_id),
                request_id=str(request.request_id),
                trigger_message_id=int(request.trigger_message_id),
                run_metadata=run_metadata,
            )
            agent_sessions = AgentSessionRepository(db)
            if was_queued:
                await agent_sessions.promote_queued_input_message(
                    int(request.trigger_message_id), str(run.id)
                )
            else:
                await agent_sessions.bind_input_message_to_run(run)
            await AgentRunRequestQueueRepository(db).mark_dispatched(
                str(request.request_id), run_id=str(run.id), now=now
            )
    except IntegrityError as exc:
        if not _is_active_run_unique_conflict(exc):
            raise
        logger.info(
            "AgentRun 单活约束冲突，保留等待区请求：request_id=%s thread_id=%s",
            request.request_id,
            request.thread_id,
        )
        return None

    request.status = "dispatched"
    request.dispatched_run_id = str(run.id)
    request.dispatched_at = now
    request.updated_at = now
    return run


async def dispatch_head_in_transaction(
    *,
    db: AsyncSession,
    agent_session: AgentSession,
    allow_paused: bool = False,
    expected_request_id: str | None = None,
    skip_model_check_request_id: str | None = None,
) -> tuple[AgentRun | None, str | None]:
    """在已持会话锁事务内按队头顺序尝试转换为 AgentRun，跳过并收敛毒丸请求。"""
    queue_repo = AgentRunRequestQueueRepository(db)
    uid = str(agent_session.uid)
    thread_id = str(agent_session.thread_id)
    last_poison_error: str | None = None

    while True:
        head = await queue_repo.pop_next_queued_for_thread(thread_id)
        if head is None:
            return None, last_poison_error
        if expected_request_id is not None and str(head.request_id) != expected_request_id:
            return None, last_poison_error

        state = await get_thread_queue_state(
            db=db,
            uid=uid,
            thread_id=thread_id,
            head=head,
            head_loaded=True,
        )
        if allow_paused:
            if state.status not in {"paused", "ready"}:
                return None, last_poison_error
        elif state.status != "ready":
            return None, last_poison_error

        run_metadata = {
            **dict(head.agent_request_config or {}),
            "request_id": str(head.request_id),
        }
        if str(head.request_id) != skip_model_check_request_id:
            try:
                await get_enabled_model(
                    db, run_metadata.get("model_spec"), category="chat"
                )
            except (LookupError, ValueError) as exc:
                last_poison_error = str(exc)
                logger.warning(
                    "等待区队头请求模型不可用，收敛为 failed：request_id=%s error=%s",
                    head.request_id,
                    last_poison_error,
                )
                await queue_repo.mark_failed(
                    str(head.request_id), error=last_poison_error
                )
                if expected_request_id is not None:
                    return None, last_poison_error
                continue

        run = await dispatch_request_to_run(
            db,
            request=head,
            agent_session=agent_session,
            run_metadata=run_metadata,
        )
        return run, last_poison_error


async def dispatch_next_queued_request(thread_id: str) -> AgentRun | None:
    """在会话行锁下仅对 ready 状态出队队头请求，跳过毒丸，提交后投入 ARQ。"""
    async with session_context() as db:
        agent_session = await db.scalar(
            select(AgentSession)
            .where(
                AgentSession.thread_id == thread_id,
                AgentSession.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if agent_session is None:
            return None
        run, last_poison_error = await dispatch_head_in_transaction(
            db=db,
            agent_session=agent_session,
            allow_paused=False,
        )
        if run is None:
            if last_poison_error is not None:
                await db.commit()
            return None
        await db.commit()
        return await enqueue_committed_run(db, run)


async def recover_ready_queued_requests() -> list[str]:
    """扫描存在 queued 请求的会话，仅对 ready 状态补派发队头。"""
    async with session_context() as db:
        thread_ids = await AgentRunRequestQueueRepository(
            db
        ).list_threads_with_queued_requests()

    dispatched_run_ids: list[str] = []
    for thread_id in thread_ids:
        try:
            run = await dispatch_next_queued_request(thread_id)
            if run is not None:
                dispatched_run_ids.append(str(run.id))
        except Exception:
            logger.exception("恢复派发等待区请求失败：thread_id=%s", thread_id)
    return dispatched_run_ids


async def continue_thread_queue(
    *,
    db: AsyncSession,
    current_user: User,
    thread_id: str,
) -> AgentRun:
    """在会话行锁内确认队列处于 paused，按队头顺序恢复派发并投入 ARQ。"""
    uid = str(current_user.uid)
    run: AgentRun | None = None
    last_poison_error: str | None = None
    try:
        agent_session = await AgentSessionRepository(
            db
        ).get_agent_session_by_thread_id_for_user(
            thread_id=thread_id,
            user_id=uid,
            for_update=True,
        )
        if agent_session is None:
            raise LookupError("当前会话不存在或已删除")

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
        )
        if state.status == "running":
            raise AgentRunConflictError("当前会话有正在执行的任务")
        if state.status == "interrupted":
            raise AgentRunConflictError("当前会话有待回答的问题")
        if state.status != "paused":
            raise AgentRunConflictError("当前队列不需要人工继续")

        run, last_poison_error = await dispatch_head_in_transaction(
            db=db,
            agent_session=agent_session,
            allow_paused=True,
        )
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
        status = str(request.status)
        if status in REQUEST_TERMINAL_STATUSES:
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

        # 若取消的是阻塞 paused 队列的旧队头，且新队头满足 ready，则顺势派发。
        promoted_run, _ = await dispatch_head_in_transaction(
            db=db,
            agent_session=agent_session,
            allow_paused=False,
        )
        await db.commit()
        response = {"request_id": str(cancelled.request_id), "status": "cancelled"}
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
    request_id: str,
) -> QueuedAgentRunResponse:
    """在会话行锁下将普通排队请求升级为 steer，仅允许在运行中的 chat Run 期间执行。"""
    uid = str(current_user.uid)
    try:
        queue_repo, run_repo, _agent_session, request = (
            await _require_owned_request_with_thread_lock(
                db=db,
                uid=uid,
                request_id=request_id,
            )
        )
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
                                f"/api/agent/runs/{run_id}/events?thread_id={thread_id}"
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
