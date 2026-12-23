"""会话创建、列表、检索、更新、归档与队列。"""

from fastapi import APIRouter, Response

from backend.agents.services import request_queue_service, session_service, titles
from backend.agents.services.public_resources import thread_summary
from backend.api.entities.agent import ThreadQueueSnapshotResponse
from backend.api.entities.thread import (
    ThreadDetailResponse,
    ThreadListResponse,
    ThreadRequest,
    ThreadResponse,
    ThreadSummaryResponse,
    ThreadTitleRequest,
    ThreadTitleResponse,
    ThreadUpdateRequest,
)
from backend.api.errors import agent_response as respond

from .controllers import Context
from .schemas import CommandKey

router = APIRouter(prefix="/sessions")


@router.post("", status_code=201, response_model=ThreadResponse)
async def create_session(payload: ThreadRequest, context: Context, idempotency_key: CommandKey):
    session = await respond(
        session_service.create_thread(
            context.db,
            uid=context.uid,
            agent_id=payload.agent_id,
            title=payload.title,
            metadata=payload.metadata,
            project_id=payload.project_id,
            idempotency_key=idempotency_key,
        )
    )
    return ThreadResponse(**thread_summary(session), uid=context.uid)


@router.get("", response_model=ThreadListResponse)
async def list_sessions(
    context: Context,
    limit: int = 20,
    after: str | None = None,
    project_id: str | None = None,
    unassigned: bool = False,
    is_pinned: bool | None = None,
):
    return await respond(
        session_service.list_threads(
            context.db,
            uid=context.uid,
            limit=limit,
            cursor=after,
            query=None,
            project_id=project_id,
            unassigned=unassigned,
            pinned=is_pinned,
        )
    )


@router.get("/search", response_model=ThreadListResponse)
async def search_sessions(
    context: Context,
    q: str,
    limit: int = 20,
    after: str | None = None,
    project_id: str | None = None,
    unassigned: bool = False,
    is_pinned: bool | None = None,
):
    return await respond(
        session_service.list_threads(
            context.db,
            uid=context.uid,
            limit=limit,
            cursor=after,
            query=q,
            project_id=project_id,
            unassigned=unassigned,
            pinned=is_pinned,
        )
    )


@router.get("/{session_id}", response_model=ThreadDetailResponse)
async def get_session(
    session_id: str,
    context: Context,
    message_limit: int = 100,
    before_message_id: int | None = None,
):
    return await respond(
        session_service.get_thread_detail(
            context.db,
            uid=context.uid,
            thread_id=session_id,
            message_limit=message_limit,
            before_message_id=before_message_id,
        ),
        invalid=400,
    )


@router.post("/{session_id}", response_model=ThreadSummaryResponse)
async def update_session(session_id: str, payload: ThreadUpdateRequest, context: Context):
    return await respond(
        session_service.update_thread(
            context.db,
            uid=context.uid,
            thread_id=session_id,
            fields=payload.model_fields_set,
            title=payload.title,
            metadata=payload.metadata,
            project_id=payload.project_id,
            pinned=payload.pinned,
        )
    )


@router.post("/{session_id}/title-suggestion", response_model=ThreadTitleResponse)
async def generate_title(session_id: str, payload: ThreadTitleRequest, context: Context):
    title = await respond(
        titles.generate_thread_title(
            context.db,
            uid=context.uid,
            thread_id=session_id,
            query=payload.query,
        )
    )
    return ThreadTitleResponse(title=title)


@router.post("/{session_id}/archive", status_code=204)
async def archive_session(session_id: str, context: Context):
    await respond(session_service.delete_thread(context.db, uid=context.uid, thread_id=session_id))
    return Response(status_code=204)


@router.get("/{session_id}/queue", response_model=ThreadQueueSnapshotResponse)
async def get_queue(session_id: str, context: Context):
    return await respond(request_queue_service.get_thread_queue_snapshot(db=context.db, uid=context.uid, thread_id=session_id))
