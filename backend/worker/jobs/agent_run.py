import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from arq.worker import RetryJob
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import select
from sqlalchemy.exc import DisconnectionError, OperationalError

from backend.agents.repositories import AgentRunRepository
from backend.agents.repositories.agent_run_repository import (
    AGENT_RUN_TERMINAL_STATUSES,
)
from backend.agents.repositories.agent_turn_repository import get_turn_wait
from backend.agents.services.execution import resume_agent_response, stream_agent_response
from backend.agents.services.input_message_service import build_agent_input_msg
from backend.agents.services.run_lifecycle import TurnSettlement
from backend.agents.services.scheduler import (
    dispatch_next_queued_request,
)
from backend.configs import config
from backend.database import postgres_manager
from backend.database.models import AgentRun, Message, User
from backend.sandbox.transport import run_owner
from backend.service.arq_queue_servcie import clear_agent_run_cancel_signal
from backend.utils import logger
from backend.worker.lease import (
    WORKER_MAX_TRIES,
    AgentRunController,
    create_run_owner,
    notify_run_terminal,
    recover_cooperation_waits,
    release_run_for_retry,
    set_run_running,
    set_run_terminal,
    suspend_for_turns,
)
from backend.worker.stream import (
    StreamEventSmoother,
    cancellable_stream,
    map_stream_event,
    normalize_stream_agent_chunk,
    resolve_thread_id,
    write_end_stream_event,
    write_stream_event,
)


class RetryableWorkerError(RetryJob):
    """显式标记需要交给 ARQ 重试的 Worker 错误。"""


_PREPARATION_RETRY_ERRORS = (
    asyncio.CancelledError, RetryJob, ConnectionError, TimeoutError, DisconnectionError,
    OperationalError, RedisConnectionError, RedisTimeoutError,
)


async def _get_user(uid: str) -> User | None:
    """获取到当前前的user"""
    async with postgres_manager.get_async_session_context() as db:
        result = await db.execute(select(User).where(User.uid == uid))
        return result.scalar_one_or_none()


async def _get_agent_input_msg(message_id: int | None) -> Message | None:
    async with postgres_manager.get_async_session_context() as db:
        result = await db.execute(select(Message).where(Message.id == message_id))
        return result.scalar_one_or_none()


async def _get_agent_run(run_id: str):
    async with postgres_manager.get_async_session_context() as db:
        agent_run_repo = AgentRunRepository(db)
        return await agent_run_repo.get_run(run_id)


async def _discard_cancel_signal(run_id: str) -> None:
    try:
        await clear_agent_run_cancel_signal(run_id)
    except Exception:
        # Redis 的信号有 TTL，删除异常不能把已提交的取消改写成失败。
        logger.exception("已取消 Run 的 Redis 信号删除失败：run_id=%s", run_id)


async def finalize_run(
    run_id: str,
    *,
    status: str,
    worker_id: str,
    thread_id: str,
    payload: dict[str, Any] | None = None,
    error: str | None = None,
    error_type: str | None = None,
    settlement: TurnSettlement | None = None,
) -> tuple[str | None, bool]:
    terminal_error = error
    terminal_error_type = error_type
    if status == "interrupted" and payload is not None:
        terminal_error = json.dumps(payload, ensure_ascii=False)
        terminal_error_type = str(payload.get("name") or "interrupted")

    if settlement is None:
        agent_status, changed = await set_run_terminal(
            run_id, status=status, worker_id=worker_id, error=terminal_error, error_type=terminal_error_type,
        )
    else:
        if settlement.run_id != run_id:
            raise ValueError("结算回执不属于当前 Run")
        agent_status, changed = settlement.status, True
        await notify_run_terminal(
            run_id, agent_status, settlement.turn_id, next_run_id=settlement.next_run_id,
        )

    end_payload = dict(payload or {}) if status == agent_status else {}
    if settlement is not None and settlement.next_run_id:
        end_payload["next_run_id"] = settlement.next_run_id
    end_payload["status"] = agent_status
    if error is not None and status == agent_status:
        end_payload["error"] = error

    try:
        # 中断终态已随 checkpoint 消息提交，仍需发布对应流事件。
        if (changed and agent_status) or (
            status == "interrupted" and agent_status in {"interrupted", "cancelled"}
        ):
            if agent_status == "interrupted":
                event_type, interaction_payload = map_stream_event(
                    {
                        "status": "ask_human",
                        "run_id": run_id,
                        "pending_interrupt": payload or {},
                    }
                )
                await write_stream_event(
                    run_id,
                    event_type,
                    interaction_payload,
                    thread_id,
                )
            await write_end_stream_event(run_id, end_payload, thread_id)
    except Exception:
        logger.exception("已提交的 Agent Run 终态事件发布失败：run_id=%s", run_id)
    finally:
        if (changed or status == "interrupted") and agent_status == "cancelled":
            await _discard_cancel_signal(run_id)

    return agent_status, changed


async def process_agent_run(ctx, run_id: str):
    """执行时限早于 ARQ 的保护超时，给数据库结算留出时间。"""
    async with asyncio.timeout(config.arq_job_timeout_seconds) as deadline:
        return await _process_agent_run(ctx, run_id, deadline)


async def _process_agent_run(ctx, run_id: str, deadline: asyncio.Timeout):
    worker_id = create_run_owner(ctx)
    run_claimed = False
    agent_stream_started = False
    terminal_flag = False
    settlement: TurnSettlement | None = None
    run_controller = None
    stream_event_smoother = None
    try:
        agent_run_event: AgentRun | None = await _get_agent_run(run_id)
        if agent_run_event is None:
            logger.error(f"当前agent运行id：{run_id} 不存在")
            return

        # agent_status 是当前 Run 生命周期的唯一状态字段。
        initial_status = str(agent_run_event.agent_status)
        if initial_status in AGENT_RUN_TERMINAL_STATUSES:
            if initial_status == "completed":
                try:
                    await dispatch_next_queued_request(str(agent_run_event.thread_id))
                except Exception:
                    logger.exception(
                        "补派发已完成 Run 对应的等待区请求失败：thread_id=%s run_id=%s",
                        agent_run_event.thread_id,
                        run_id,
                    )
            return {"run_id": run_id, "status": initial_status}

        running_run = await set_run_running(run_id, worker_id=worker_id)
        if running_run is None:
            logger.info("Agent Run 未领取，跳过执行：run_id=%s", run_id)
            return
        running_status = str(running_run.agent_status)
        if running_status in AGENT_RUN_TERMINAL_STATUSES:
            return {"run_id": run_id, "status": running_status}
        run_claimed = True
        if running_status == "cancel_requested":
            await set_run_terminal(run_id, worker_id=worker_id, status="cancelled")
            await _discard_cancel_signal(run_id)
            return

        # 认领时重新读取等待标记，不能使用领取前的旧快照。
        turn_wait = get_turn_wait(running_run)
        # 构建agent内部的参数
        uid = agent_run_event.uid
        agent_slug = agent_run_event.agent_id
        request_id = agent_run_event.request_id
        thread_id = agent_run_event.thread_id

        run_type = str(agent_run_event.run_type)
        agent_input_message_formatted = None
        if run_type != "resume" and not turn_wait:
            agent_input_message = await _get_agent_input_msg(
                message_id=agent_run_event.trigger_message_id
            )
            if agent_input_message is None:
                error = f"Input message not found: {agent_run_event.trigger_message_id}"
                logger.error(
                    f"当前agent运行id：{run_id} 的输入消息不存在："
                    f"{agent_run_event.trigger_message_id}"
                )
                await set_run_terminal(
                    run_id,
                    worker_id=worker_id,
                    status="failed",
                    error=error,
                    error_type="LookupError",
                )
                return

            agent_input_message_formatted = build_agent_input_msg(
                query=agent_input_message.content,
                msg_type=agent_input_message.message_type,
                image_content=agent_input_message.image_content,
                msg_metadata=dict(agent_input_message.msg_metadata or {}),
            )

        # 配置整体metadata
        user = await _get_user(uid=uid)  # ty:ignore[invalid-argument-type]

        if not user:
            error = f"User not found: {uid}"
            await set_run_terminal(
                run_id,
                worker_id=worker_id,
                status="failed",
                error=error,
                error_type="LookupError",
            )
            return

        # Run 类型由创建入口显式落库；created_by_run_id 只保留运行间的关联关系。
        metadata = {
            **dict(agent_run_event.run_metadata or {}),
            "run_id": run_id,
            "worker_id": worker_id,
            "request_id": request_id,
            "trigger_message_id": (
                str(agent_run_event.trigger_message_id)
                if agent_run_event.trigger_message_id is not None
                else None
            ),
            "agent_slug": agent_slug,
            "thread_id": thread_id,
            "uid": user.uid,  # ty:ignore[unresolved-attribute]
            "run_type": run_type,
            "turn_id": getattr(agent_run_event, "turn_id", None),
            "created_by_run_id": getattr(agent_run_event, "created_by_run_id", None),
        }

        run_controller = AgentRunController(run_id, worker_id=worker_id)
        run_controller.start()
        owner_token = run_owner.set(worker_id)
        try:
            await write_stream_event(
                run_id,
                "status",
                {"status": "running"},
                str(thread_id),
            )
            dispatch_on_exit = False
            stream_event_smoother = StreamEventSmoother(
                run_id=run_id,
                character_limit=512,
                interval_ms=100,
            )

            def record_settlement(receipt: TurnSettlement) -> None:
                nonlocal settlement
                settlement = receipt

            if run_type == "resume" or turn_wait:
                answers = {item["id"]: True for item in turn_wait["groups"]} if turn_wait else metadata["resume"]["answers"]
                stream_thread_events: AsyncIterator = resume_agent_response(
                    resume_input=answers,
                    thread_id=thread_id,
                    runtime_metadata=metadata,
                    current_user=user,
                    on_settled=record_settlement,
                )
            else:
                if agent_input_message_formatted is None:
                    raise RuntimeError("普通 Agent Run 缺少输入消息")
                stream_thread_events = stream_agent_response(
                    agent_slug=agent_slug,
                    thread_id=thread_id,
                    runtime_metadata=metadata,
                    thread_input_message=agent_input_message_formatted,
                    current_user=user,
                    on_settled=record_settlement,
                )

            agent_stream_started = True
            async for steam_agent_chunk in cancellable_stream(
                stream_thread_events,
                run_controller=run_controller,
            ):
                for strem_agent_chunk in normalize_stream_agent_chunk(
                    steam_agent_chunk
                ):
                    current_thread_id = resolve_thread_id(
                        strem_agent_chunk,
                        str(thread_id),
                    ) or str(thread_id)

                    status = strem_agent_chunk.get("status") or "some_event"

                    if status == "loading":
                        await stream_event_smoother.append(
                            strem_agent_chunk,
                            current_thread_id,
                        )
                    else:
                        await stream_event_smoother.release(
                            thread_id=current_thread_id
                        )

                        if current_thread_id != str(thread_id):
                            event_type, payload = map_stream_event(
                                strem_agent_chunk
                            )
                            if event_type != "end":
                                await write_stream_event(
                                    run_id,
                                    event_type,
                                    payload,
                                    current_thread_id,
                                )

                        # 已提交的终态会使 is_cancelled() 返回 True，以服务回执为准。
                        if settlement is None and status != "ask_human" and await run_controller.is_cancelled():
                            raise asyncio.CancelledError(f"当前 Agent run： {run_id}已取消")

                        elif status == "waiting_for_turns":
                            await stream_event_smoother.release()
                            if settlement is None:
                                await suspend_for_turns(run_id, worker_id, strem_agent_chunk["groups"])
                            elif settlement.status != "interrupted":
                                await finalize_run(
                                    run_id, worker_id=worker_id, thread_id=str(thread_id),
                                    status=settlement.status, settlement=settlement,
                                )
                                return {"run_id": run_id, "status": settlement.status}
                            else:
                                await notify_run_terminal(run_id, settlement.status, settlement.turn_id)
                                await recover_cooperation_waits(waiting_turn_id=settlement.turn_id)
                            return {"run_id": run_id, "status": "waiting_for_turns"}
                        elif status == "ask_human":
                            interrupt_payload = strem_agent_chunk.get("pending_interrupt")
                            if not isinstance(interrupt_payload, dict):
                                raise ValueError(
                                    "ask_human chunk 缺少 pending_interrupt payload"
                                )
                            await stream_event_smoother.release()
                            agent_status, changed = await finalize_run(
                                run_id,
                                worker_id=worker_id,
                                thread_id=str(thread_id),
                                status="interrupted",
                                payload=interrupt_payload,
                                settlement=settlement,
                            )
                            terminal_flag = (
                                agent_status in AGENT_RUN_TERMINAL_STATUSES
                            )
                        elif status == "error":
                            agent_status, _ = await finalize_run(
                                run_id,
                                worker_id=worker_id,
                                status="failed",
                                payload={"chunk": strem_agent_chunk},
                                thread_id=str(thread_id),
                                error=strem_agent_chunk.get("error"),
                                error_type=strem_agent_chunk.get("error_type"),
                            )
                            terminal_flag = (
                                agent_status in AGENT_RUN_TERMINAL_STATUSES
                            )
                        elif status == "finished":
                            agent_status, changed = await finalize_run(
                                run_id,
                                worker_id=worker_id,
                                status="completed",
                                thread_id=str(thread_id),
                                payload={**strem_agent_chunk, "chunk": strem_agent_chunk},
                                settlement=settlement,
                            )
                            dispatch_on_exit = changed and agent_status == "completed"
                            terminal_flag = (
                                agent_status in AGENT_RUN_TERMINAL_STATUSES
                            )
                        else:
                            event_type, payload = map_stream_event(
                                strem_agent_chunk
                            )
                            if event_type != "end":
                                await write_stream_event(
                                    run_id,
                                    event_type,
                                    payload,
                                    current_thread_id,
                                )
            await stream_event_smoother.release()
            if terminal_flag:
                if dispatch_on_exit:
                    try:
                        await dispatch_next_queued_request(str(thread_id))
                    except Exception:
                        logger.exception(
                            "派发等待区下一条请求失败：thread_id=%s run_id=%s",
                            thread_id,
                            run_id,
                        )
                return

            if not terminal_flag:
                if await run_controller.is_cancelled():
                    raise asyncio.CancelledError(f"run {run_id} cancelled")

            protocol_error = "Agent stream ended without terminal status"
            logger.error("%s: run_id=%s", protocol_error, run_id)
            return await finalize_run(
                run_id,
                worker_id=worker_id,
                status="failed",
                thread_id=str(thread_id),
                error=protocol_error,
                error_type="RuntimeError",
            )
        finally:
            run_owner.reset(owner_token)
            await run_controller.close()
    except (Exception, asyncio.CancelledError) as exc:
        # checkpoint 事务可能已提交，而最后一个 chunk 尚未到达或发布失败。
        # 此时绝不把已提交的成功、挂起或转向改写成失败，也不重复执行。
        if terminal_flag:
            logger.exception("终态后的流清理中止：run_id=%s", run_id)
            return
        if settlement is not None:
            await notify_run_terminal(
                run_id, settlement.status, settlement.turn_id, next_run_id=settlement.next_run_id,
            )
            return {"run_id": run_id, "status": settlement.status}

        cancelled = isinstance(exc, asyncio.CancelledError)
        if not run_claimed and cancelled:
            raise

        if agent_stream_started:
            assert run_controller is not None and stream_event_smoother is not None
            if cancelled:
                try:
                    await stream_event_smoother.release()
                except Exception:
                    logger.exception("取消时发送剩余的流事件失败：run_id=%s", run_id)
                stopped = await run_controller.is_cancelled()
                if getattr(run_controller, "lease_lost", False):
                    logger.warning("Agent Run 租约丢失，退出执行：run_id=%s", run_id)
                    return
                if stopped:
                    return await finalize_run(
                        run_id, worker_id=worker_id, status="cancelled", thread_id=str(thread_id),
                    )
        elif not deadline.expired() and isinstance(exc, _PREPARATION_RETRY_ERRORS):
            # 只允许在调用模型和工具之前重试。ARQ 计数和数据库执行次数均有上限。
            if ctx.get("job_try", 1) < WORKER_MAX_TRIES and (
                not run_claimed or await release_run_for_retry(run_id, worker_id=worker_id)
            ):
                if cancelled or isinstance(exc, RetryJob):
                    raise
                raise RetryableWorkerError(str(exc)) from exc

        if deadline.expired():
            error_type = "ExecutionTimeout"
            error = f"任务执行超过 {config.arq_job_timeout_seconds} 秒"
        elif cancelled:
            error_type = "WorkerShutdownError"
            error = "执行流被中止，外部操作结果未知" if agent_stream_started else "执行准备被中止，无法继续重试"
        else:
            error_type, error = type(exc).__name__, str(exc)

        if agent_stream_started:
            result = await finalize_run(
                run_id, worker_id=worker_id, status="failed", thread_id=str(thread_id),
                error=error, error_type=error_type,
            )
            if cancelled or result[0] == "cancelled":
                return result
        elif run_claimed:
            # 仓储在同一 Run 锁内裁决并发取消和租约，旧 owner 不能结算新 attempt。
            status, changed = await set_run_terminal(
                run_id, worker_id=worker_id, status="failed", error=error, error_type=error_type,
            )
            if status == "cancelled" and changed:
                await _discard_cancel_signal(run_id)
            if cancelled or status == "cancelled":
                return status, changed

        if isinstance(exc, RetryJob):
            # 流已启动或已用尽尝试次数，不能让 ARQ 再次执行业务。
            raise RuntimeError(str(exc)) from exc
        raise
