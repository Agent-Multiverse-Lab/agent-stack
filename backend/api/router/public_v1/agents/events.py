"""向指定会话投递消息、恢复和控制操作，订阅同一资源的 SSE。"""

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from backend.api.sse import event_stream
from backend.configs import config
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution import request_queue as request_queue_service
from backend.services.agent_service.execution import runs as run_service

from .controllers import Context
from .schemas import CancelEvent, CommandKey, SessionEventCreate
from .subscriptions import session_events, split_cursor

router = APIRouter(prefix="/sessions/{session_id}")


@router.post("/events", status_code=202)
async def submit_event(session_id: str, payload: SessionEventCreate, idempotency_key: CommandKey, context: Context):
    event = payload.events[0]
    if not config.enable_run_queue and event.type not in {
        "agent.session.input.cancel", "agent.session.input.cancel_input", "agent.session.tree.stop",
    }:
        raise HTTPException(503, "请开启 ARQ 队列模式")
    try:
        result = await context.submit(session_id, event, idempotency_key)
        receipt = await context.receipt(session_id, idempotency_key)
        return {**receipt, **result}
    except AgentRunConflictError as exc:
        if exc.run_id:
            return JSONResponse(status_code=409, content={"detail": str(exc), "run_id": exc.run_id})
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404 if isinstance(event, CancelEvent) else 422, str(exc)) from exc


@router.get("/events", response_class=StreamingResponse)
async def observe_events(
    session_id: str, context: Context, run_id: str | None = None, input_id: str | None = None,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
):
    """不指定过滤器时跟随整个会话。指定输入或运行时仅发送对应事件，直到终态。所有可访问会话使用相同的订阅方式。"""
    if run_id and input_id:
        raise HTTPException(400, "只能指定一个事件来源")
    if input_id:
        await context.require_input(session_id, input_id)
        events = request_queue_service.stream_request_events(request_id=input_id, current_uid=context.uid)
    elif run_id:
        await context.require_run(session_id, run_id)
        _, cursor = split_cursor(last_event_id, run_id=run_id)
        events = run_service.stream_agent_run_events(
            run_id=run_id, current_uid=context.uid, thread_id=session_id, after_id=cursor,
        )
    else:
        await context.require_session(session_id)
        previous, cursor = split_cursor(last_event_id)
        if previous:
            await context.require_run(session_id, previous)
        events = session_events(context.uid, session_id, previous, cursor)
    await context.db.close()
    return event_stream(events)
