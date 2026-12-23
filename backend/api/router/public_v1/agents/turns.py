"""会话内的轮次、输入、执行段和回执。"""

from typing import Literal

from fastapi import APIRouter, Query

from backend.agents.services.public_items import list_session_items
from backend.agents.services.public_resources import public_run
from backend.api.entities.agent import AgentRunRequestViewResponse
from backend.api.entities.thread import TurnItemsResponse, TurnListResponse, TurnResponse
from backend.api.errors import agent_response as respond

from .controllers import Context

router = APIRouter(prefix="/sessions/{session_id}")


@router.get("/receipt")
async def get_receipt(session_id: str, context: Context, idempotency_key: str = Query(min_length=1, max_length=128)):
    await context.require_session(session_id)
    return await context.receipt(session_id, idempotency_key)


@router.get("/inputs/{input_id}", response_model=AgentRunRequestViewResponse)
async def get_input(session_id: str, input_id: str, context: Context):
    return await context.require_input(session_id, input_id)


@router.get("/runs/{run_id}")
async def get_run(session_id: str, run_id: str, context: Context):
    return public_run(await context.require_run(session_id, run_id))


@router.get("/items")
async def list_items(
    session_id: str,
    context: Context,
    message_limit: int = Query(100, ge=1, le=100),
    before_message_id: int | None = None,
):
    session = await context.require_session(session_id)
    return await respond(
        list_session_items(
            context.db,
            session,
            message_limit=message_limit,
            before_message_id=before_message_id,
        ),
        invalid=400,
    )


@router.get("/turns", response_model=TurnListResponse)
async def list_turns(
    session_id: str,
    context: Context,
    after: str | None = None,
    limit: int = Query(20, ge=1, le=100),
    order: Literal["asc", "desc"] = "desc",
):
    return await respond(
        context.turns.list_turn_page(
            uid=context.uid,
            thread_id=session_id,
            after=after,
            limit=limit,
            order=order,
        ),
        invalid=400,
    )


@router.get("/turns/{turn_id}", response_model=TurnResponse)
async def get_turn(session_id: str, turn_id: str, context: Context):
    return await respond(context.turns.get_turn_snapshot(uid=context.uid, thread_id=session_id, turn_id=turn_id))


@router.get("/turns/{turn_id}/items", response_model=TurnItemsResponse)
async def list_turn_items(
    session_id: str,
    turn_id: str,
    context: Context,
    message_limit: int = Query(100, ge=1, le=100),
    before_message_id: int | None = None,
):
    return await respond(
        context.turns.list_turn_items(
            uid=context.uid,
            thread_id=session_id,
            turn_id=turn_id,
            message_limit=message_limit,
            before_message_id=before_message_id,
        ),
        invalid=400,
    )
