"""会话 API 的错误与流响应。"""

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from backend.agents.services.session_service import ThreadConflictError
from backend.exception import AgentRunConflictError


async def respond(operation, *, invalid: int = 422):
    try:
        return await operation
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ThreadConflictError, AgentRunConflictError) as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(invalid, str(exc)) from exc


def event_stream(events):
    return StreamingResponse(
        events, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
