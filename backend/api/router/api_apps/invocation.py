"""独立的应用密钥依赖只挂载到受限调用路由。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request, Response, Security
from fastapi.security import APIKeyHeader
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.errors import agent_response
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.services.agent_service.api_apps import KEY_PREFIX, resolve_call
from backend.services.agent_service.repositories import AgentRepository
from backend.services.agent_service.sessions.app_sessions import AppSessions

from .schemas import EXTERNAL_ID, AnswerInput, InputResult, SendInput, SessionInfo, SessionList, StartSession

router = APIRouter(prefix="/app/v1", tags=["应用调用"])
credential = APIKeyHeader(name="X-App-Key", scheme_name="AppKey", auto_error=False)
CommandKey = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")]
Identifier = Annotated[str, Path(pattern=r"^[0-9a-f-]{36}$")]


async def authenticate(
    request: Request, response: Response,
    external_id: Annotated[str, Header(alias="X-End-User-Id", pattern=EXTERNAL_ID)],
    secret: str | None = Security(credential), db: AsyncSession = Depends(get_db),
) -> AppSessions:
    if (
        not secret or not secret.startswith(KEY_PREFIX) or len(secret) != len(KEY_PREFIX) + 43
        or "authorization" in request.headers
        or len(request.headers.getlist("x-app-key")) != 1 or len(request.headers.getlist("x-end-user-id")) != 1
    ):
        raise HTTPException(401, "请使用应用密钥和唯一的终端用户标识")
    identity = await resolve_call(db, secret, external_id)
    if identity is None:
        raise HTTPException(401, "应用密钥或终端身份无效")
    response.headers["Cache-Control"] = "no-store"
    return AppSessions(db, *identity)


Context = Annotated[AppSessions, Depends(authenticate)]


@router.get("/agent")
async def get_agent(context: Context) -> dict[str, str]:
    agent = await AgentRepository(context.db).get_by_slug_for_run_type(context.app.agent_id)
    if not agent:
        raise HTTPException(404, "智能体不可用")
    return {"id": agent.slug, "name": agent.name}


@router.post("/sessions", status_code=201, response_model=SessionInfo)
async def create_session(context: Context, payload: StartSession, idempotency_key: CommandKey):
    return await agent_response(context.create(payload.title, idempotency_key))


@router.get("/sessions", response_model=SessionList)
async def list_sessions(context: Context, limit: int = Query(20, ge=1, le=100), cursor: str | None = Query(None, max_length=1024)):
    return await agent_response(context.list_sessions(limit, cursor))


@router.post("/sessions/{session_id}/inputs", status_code=202)
async def submit_input(session_id: Identifier, context: Context, payload: SendInput, idempotency_key: CommandKey) -> dict[str, str]:
    if not config.enable_run_queue:
        raise HTTPException(503, "应用调用需要开启执行队列")
    return await agent_response(context.submit(session_id, payload.text, idempotency_key))


@router.get("/sessions/{session_id}/inputs/{input_id}", response_model=InputResult, response_model_exclude_unset=True)
async def get_input(session_id: Identifier, input_id: Identifier, context: Context):
    return await agent_response(context.result(session_id, input_id))


@router.post("/sessions/{session_id}/inputs/{input_id}/answers", status_code=202)
async def answer_input(
    session_id: Identifier, input_id: Identifier, context: Context,
    payload: AnswerInput, idempotency_key: CommandKey, request: Request,
) -> dict[str, str]:
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise HTTPException(422, "请提供唯一的幂等键")
    if not config.enable_run_queue:
        raise HTTPException(503, "应用调用需要开启执行队列")
    return await agent_response(context.answer(
        session_id, input_id, payload.waitpoint_id, payload.answers, idempotency_key,
    ))
