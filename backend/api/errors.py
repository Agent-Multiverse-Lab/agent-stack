"""将服务异常映射为 HTTP 状态码，冲突类型由各业务域指定。"""

from collections.abc import Awaitable

from fastapi import HTTPException

from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.sessions.management import ThreadConflictError
from backend.services.knowledge_service.errors import KnowledgeConflict


async def _respond[T](operation: Awaitable[T], conflicts: tuple[type[Exception], ...], invalid: int) -> T:
    try:
        return await operation
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except conflicts as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(invalid, str(exc)) from exc


async def agent_response[T](operation: Awaitable[T], *, invalid: int = 422) -> T:
    return await _respond(operation, (ThreadConflictError, AgentRunConflictError), invalid)


async def knowledge_response[T](operation: Awaitable[T]) -> T:
    return await _respond(operation, (KnowledgeConflict,), 422)
