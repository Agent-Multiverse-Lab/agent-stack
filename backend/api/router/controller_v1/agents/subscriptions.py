"""会话流跨执行段订阅。游标包含执行段标识，避免不同 Redis Stream 共用偏移量。"""

import asyncio
import re

from fastapi import HTTPException

from backend.infrastructure.database.session import session_context
from backend.services.agent_service.execution.runs import stream_agent_run_events
from backend.services.agent_service.repositories import AgentSessionRepository, AgentTurnRepository
from backend.services.agent_service.sessions.access import require_thread


def split_cursor(value: str | None, *, run_id: str | None = None) -> tuple[str | None, str]:
    if not value:
        return None, "0-0"
    segment, _, offset = value.rpartition(":")
    if (not re.fullmatch(r"[0-9]{1,20}-[0-9]{1,20}", offset)
            or (run_id and segment and segment != run_id) or (not run_id and not segment)):
        raise HTTPException(400, "无效的会话事件游标")
    return segment or run_id, offset


async def session_events(uid: str, thread_id: str, previous: str | None, cursor: str):
    last_run = None
    while True:
        async with session_context() as db:
            try:
                session = await require_thread(AgentSessionRepository(db), uid, thread_id)
            except LookupError:
                return
            views = await AgentTurnRepository(db).list_current_views(session_ids=[session.id], uid=uid)
            view = views.get(session.id)
            run_id = view[1].id if view and view[1] else None
        if not run_id or run_id == last_run:
            yield ": keep-alive\n\n"
            await asyncio.sleep(2)
            continue
        if previous and previous != run_id:
            yield 'event: agent.session.resync\ndata: {"type":"agent.session.resync"}\n\n'
        async for frame in stream_agent_run_events(
            run_id=run_id, current_uid=uid, thread_id=thread_id, after_id=cursor if previous == run_id else "0-0",
        ):
            yield re.sub(r"(?m)^id: ?", f"id: {run_id}:", frame, count=1)
        previous, last_run = None, run_id
