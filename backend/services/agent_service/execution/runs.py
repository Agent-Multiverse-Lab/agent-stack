from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentTurn, User
from backend.infrastructure.database.session import session_context
from backend.infrastructure.observability import logger
from backend.infrastructure.queue.agent_runs import (
    build_agent_chunk_envolope,
    enqueue_agent_run,
    publish_agent_run_cancel_signal,
    read_agent_run_stream_events,
    read_recent_agent_run_stream_events,
)
from backend.services.agent_service.errors import AgentRunConflictError, AgentRunTimeOut
from backend.services.agent_service.event_types import TERMINAL_EVENTS
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.execution.scheduler import enqueue_committed_run
from backend.services.agent_service.execution.sse import format_agent_run_sse
from backend.services.agent_service.execution.turns import TurnService
from backend.services.agent_service.models.inputs import AgentInputReceipt
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository
from backend.services.agent_service.repositories.agent_run_repository import AGENT_RUN_TERMINAL_STATUSES

SUBAGENT_PROGRESS_EVENT_COUNT = 5


async def create_resume_agent_run(
    *,
    db: AsyncSession,
    current_user: User,
    interrupted_run_id: str,
    agent_id: str,
    thread_id: str,
    request_metadata: dict[str, Any],
    model_spec: str | None = None,
    receipt: AgentInputReceipt | None = None,
) -> AgentRun:
    if model_spec is not None or {"model", "model_spec"} & request_metadata.keys():
        raise ValueError("恢复请求继承父 Run 模型，不能指定模型")
    if not thread_id:
        raise AgentRunConflictError("恢复请求的会话 ID 不能为空")
    if request_metadata.get("type") != "resume":
        raise ValueError("恢复接口要求 request_metadata.type 为 resume")

    run_metadata = dict(request_metadata)
    run_metadata.pop("type")
    for internal_key in ("cooperation_resume", "turn_wait", "waitpoint_id", "previous_run_id", "next_run_id", "interrupt"):
        run_metadata.pop(internal_key, None)
    run_metadata.pop("waiting_for_turns", None)
    resume = run_metadata.get("resume")
    if not isinstance(resume, dict):
        raise ValueError("request_metadata.resume 必须是对象")
    answers = resume.get("answers")
    if not isinstance(answers, dict) or not answers or not all(
        isinstance(key, str) and key and isinstance(value, str)
        for key, value in answers.items()
    ):
        raise ValueError("request_metadata.resume.answers 必须是非空回答字典")
    run_metadata["resume"] = {"answers": dict(answers)}
    request_id = str(run_metadata.get("request_id") or uuid.uuid4())
    run_metadata["request_id"] = request_id

    run, created = await TurnService(db).resume_turn(
        uid=str(current_user.uid), thread_id=thread_id, agent_id=agent_id,
        interrupted_run_id=interrupted_run_id, request_id=request_id, run_metadata=run_metadata,
    )
    if receipt is not None:
        receipt.run_id, receipt.turn_id = run.id, run.turn_id
        db.add(receipt)
    await db.commit()
    if not created:
        return run
    return await enqueue_committed_run(db, run, enqueue_fn=enqueue_agent_run)

async def load_agent_run_result(run_id: str, uid: str):
    return await get_agent_run_result(current_uid=uid, run_id=run_id)

async def wait_agent_run_result(run_id: str, uid: str, time_out: float = 600) -> str:
    """事件唤醒等待方，SQL 终态决定结果；超时与取消结束等待。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + time_out
    after_id = "0-0"
    while True:
        async with session_context() as db:
            run = await AgentRunRepository(db).get_user_run(run_id=run_id, uid=uid)
            if run is None:
                raise ValueError(f"Agent Run 不存在或不属于当前用户：{run_id}")
            status = str(run.agent_status)
            error = run.error
        if status == "completed":
            result = await load_agent_run_result(run_id=run_id, uid=uid)
            if result is None:
                raise RuntimeError(f"Agent Run 未保存最终消息：{run_id}")
            return result
        if status in AGENT_RUN_TERMINAL_STATUSES:
            raise RuntimeError(f"子 Agent Run {status}：{error or run_id}")
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise AgentRunTimeOut(run_id)
        try:
            events = await asyncio.wait_for(
                read_agent_run_events(
                    run_id, after_id=after_id, block_ms=max(1, min(1000, int(remaining * 1000)))
                ),
                timeout=remaining,
            )
        except TimeoutError as exc:
            raise AgentRunTimeOut(run_id) from exc
        if events:
            after_id = events[-1][0]
    
async def read_agent_run_events(
    run_id: str,
    *,
    after_id: str = "0-0",
    count: int | None = None,
    block_ms: int | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    rows = await read_agent_run_stream_events(
        run_id,
        after_id=after_id,
        count=count,
        block_ms=block_ms,
    )
    events: list[tuple[str, dict[str, Any]]] = []
    for _, stream_events in rows:
        for event_id, fields in stream_events:
            events.append((_to_text(event_id), _decode_event_fields(fields)))
    return events

async def read_subagent_progress(
    *,
    run_id: str,
    read_event_limit: int = SUBAGENT_PROGRESS_EVENT_COUNT,
) -> dict[str, Any]:
    """从 Redis Stream 读取子 Agent Run 状态和最近事件。"""

    if read_event_limit < 1:
        raise ValueError("read_event_limit 必须大于 0")

    subagent_event = await read_recent_agent_run_stream_events(
        run_id,
        count=read_event_limit,
    )
    events: list[dict[str, Any]] = []
    status = "running" if subagent_event else "pending"
    error: str | None = None
    for event_id, fields in reversed(subagent_event):
        envelope = _decode_event_fields(fields)
        event_payload = envelope.get("payload")
        payload = event_payload if isinstance(event_payload, dict) else {}
        event_status = payload.get("status")
        if isinstance(event_status, str) and event_status:
            status = event_status

        if payload.get("error") is not None:
            error = str(payload["error"])
        events.append(
            {
                "event_id": _to_text(event_id),
                "payload": envelope,
            }
        )

    return {
        "run_id": run_id,
        "status": status,
        "terminal": status in AGENT_RUN_TERMINAL_STATUSES,
        "error": error,
        "events": events,
    }

async def get_agent_run_result(
    *,
    current_uid: str,
    run_id: str,
) -> str | None:
    """按当前用户和 Run ID 从数据库读取最终 Agent 消息。"""

    async with session_context() as db:
        run = await AgentRunRepository(db).get_user_run(
            run_id=run_id,
            uid=current_uid,
        )
        if run is None:
            raise ValueError(f"Agent Run 不存在或不属于当前用户：{run_id}")
        if str(run.agent_status) != "completed":
            return None

        message = await AgentMessageRepository(db).get_run_result_message(run_id)
        if message is None:
            raise RuntimeError(f"Agent Run 未保存最终消息：{run_id}")
        return str(message.content)

async def stream_agent_run_events(
    *,
    run_id: str,
    current_uid: str,
    thread_id: str,
    after_id: str = "0-0",
) -> AsyncIterator[str]:
    async with session_context() as db:
        run = await AgentRunRepository(db).get_user_run(
            run_id=run_id,
            uid=current_uid,
            thread_id=thread_id,
        )
        if run is None:
            return

    while True:
        events = await read_agent_run_events(run_id, after_id=after_id)
        for event_id, envelope in events:
            after_id = event_id
            yield format_agent_run_sse(event_id, envelope)
            if envelope.get("event_type") in TERMINAL_EVENTS.values():
                return

        if events:
            continue

        # Redis Stream 可能尚未创建、已经过期，或漏掉了终态事件；此时以数据库为准收口 SSE。
        async with session_context() as db:
            run = await AgentRunRepository(db).get_user_run(
                run_id=run_id,
                uid=current_uid,
                thread_id=thread_id,
            )
            if run is None:
                return

            status = str(run.agent_status)
            if status == "interrupted" and getattr(run, "error_type", None) == "cooperation_wait":
                if not (run.run_metadata or {}).get("next_run_id"):
                    # 等待期间不发人工提问。恢复后沿用客户端已有的同轮切流协议。
                    continue
                status = "yielded"
            if status == "yielded":
                yield format_agent_run_sse(
                    after_id,
                    build_agent_chunk_envolope(
                        run_id=run_id, event_type=TERMINAL_EVENTS[status], thread_id=thread_id,
                        payload={"status": status, "next_run_id": (run.run_metadata or {}).get("next_run_id")},
                        created_at=datetime.now(UTC).isoformat(),
                    ),
                )
                return
            if status == "completed":
                message = await AgentMessageRepository(db).get_run_result_message(
                    run_id
                )
                if message is not None:
                    message_id = (message.msg_metadata or {}).get("langgraph_message_id") or message.operation_id or message.id
                    yield format_agent_run_sse(
                        after_id,
                        build_agent_chunk_envolope(
                            run_id=run_id,
                            event_type=EventType.OUTPUT_TEXT_SNAPSHOT,
                            thread_id=thread_id,
                            payload={"message_id": str(message_id), "text": str(message.content)},
                            created_at=datetime.now(UTC).isoformat(),
                        ),
                    )
                yield format_agent_run_sse(
                    after_id,
                    build_agent_chunk_envolope(
                        run_id=run_id,
                        event_type=TERMINAL_EVENTS[status],
                        thread_id=thread_id,
                        payload={"status": "completed"},
                        created_at=datetime.now(UTC).isoformat(),
                    ),
                )
                return

            if status in {"failed", "cancelled"}:
                yield format_agent_run_sse(
                    after_id,
                    build_agent_chunk_envolope(
                        run_id=run_id,
                        event_type=TERMINAL_EVENTS[status],
                        thread_id=thread_id,
                        payload={
                            "status": status,
                            "error": str(run.error or status),
                        },
                        created_at=datetime.now(UTC).isoformat(),
                    ),
                )
                return

            if status == "interrupted":
                interrupt_payload = dict(run.run_metadata or {}).get("interrupt")
                if isinstance(interrupt_payload, dict):
                    yield format_agent_run_sse(
                        after_id,
                        build_agent_chunk_envolope(
                            run_id=run_id,
                            event_type=EventType.INTERACTION_REQUIRED,
                            thread_id=thread_id,
                            payload={
                                **interrupt_payload,
                                "created_by_run_id": run_id,
                            },
                            created_at=datetime.now(UTC).isoformat(),
                        ),
                    )
                yield format_agent_run_sse(
                    after_id,
                    build_agent_chunk_envolope(
                        run_id=run_id,
                        event_type=TERMINAL_EVENTS[status],
                        thread_id=thread_id,
                        payload={"status": "interrupted"},
                        created_at=datetime.now(UTC).isoformat(),
                    ),
                )
                return

async def cancel_agent_run(
    *,
    run_id: str,
    current_user_id: str,
    db: AsyncSession,
    allow_subagent: bool = False,
) -> dict[str, str]:
    """取消当前用户的 Agent Run，并返回接口所需的运行信息。"""

    run = await request_cancel_agent_run(
        run_id=run_id,
        current_uid=current_user_id,
        db=db,
        allow_subagent=allow_subagent,
    )
    return {
        "run_id": str(run.id),
        "thread_id": str(run.thread_id),
        "agent_id": str(run.agent_id),
        "status": await cancel_status(db, run),
    }


async def cancel_status(db: AsyncSession, run: AgentRun) -> str:
    if run.agent_status == "cancelled" and getattr(run, "turn_id", None):
        turn = await db.get(AgentTurn, run.turn_id)
        if turn and turn.current_run_id == run.id and turn.status == "cancel_requested":
            return "cancel_requested"
    return str(run.agent_status)


async def request_cancel_agent_run(
    *,
    run_id: str,
    current_uid: str,
    db: AsyncSession,
    allow_subagent: bool = False,
) -> AgentRun:
    """持久化目标 Agent Run 的取消请求。"""

    run, signal_run_ids = await TurnService(db).cancel_run(
        run_id=run_id, current_uid=current_uid, allow_subagent=allow_subagent,
    )
    # Redis 信号只能在取消状态持久化成功后发布，避免 Worker 先收到信号。
    await db.commit()

    for signal_run_id in signal_run_ids:
        try:
            await publish_agent_run_cancel_signal(signal_run_id)
        except Exception:
            logger.exception("取消已持久化，Worker 将从数据库确认：run_id=%s", signal_run_id)
    return run

def _decode_event_fields(fields: dict[Any, Any]) -> dict[str, Any]:
    raw_event = fields.get("event") if "event" in fields else fields.get(b"event")
    if raw_event is None:
        return {}
    if isinstance(raw_event, bytes):
        raw_event = raw_event.decode()
    event = json.loads(raw_event)
    return event if isinstance(event, dict) else {"data": event}

def _to_text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)
