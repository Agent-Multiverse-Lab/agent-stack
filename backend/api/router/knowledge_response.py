"""知识库接口的业务异常映射。"""

from fastapi import HTTPException

from backend.exception.knowledge_exception import KnowledgeConflict


async def respond(operation):
    try:
        return await operation
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except KnowledgeConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
