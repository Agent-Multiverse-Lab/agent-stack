"""会话协作树、文件上传与当前用户的文件管理。"""

from fastapi import APIRouter, File, HTTPException, Response, UploadFile

from backend.api.errors import agent_response as respond
from backend.api.responses.files import download_response
from backend.api.uploads import prepare_attachment_uploads
from backend.services.agent_service import attachments as attachment_service
from backend.services.agent_service.collaboration.runtime import is_tree_stopped
from backend.services.agent_service.collaboration.sessions import session_tree
from backend.services.agent_service.sessions.access import require_root_thread

from .controllers import Context
from .schemas import AttachmentItem, AttachmentListResponse, AttachmentRenameRequest, CooperationTree, UploadedAttachmentResponse

router = APIRouter()


@router.get("/sessions/{session_id}/cooperation", response_model=CooperationTree)
async def get_cooperation_tree(session_id: str, context: Context):
    session = await context.require_session(session_id)
    root_id = session.tree_root_thread_id or session.thread_id
    root = session if session.thread_id == root_id else await respond(
        require_root_thread(context.turns.sessions, context.uid, root_id)
    )
    stopped = await is_tree_stopped(context.db, root)
    return {
        "root_thread_id": root_id,
        "sessions": await session_tree(context.db, root, stopped=stopped),
        "stopped": stopped,
    }


@router.post("/files", status_code=201, response_model=list[UploadedAttachmentResponse])
async def upload_files(context: Context, files: list[UploadFile] = File(...)):
    uploads = await prepare_attachment_uploads(files)
    responses = await attachment_service.upload_attachments(context.db, user_id=int(context.user.id), uploads=uploads)
    return [UploadedAttachmentResponse(**response) for response in responses]


@router.get("/files", response_model=AttachmentListResponse)
async def list_files(context: Context, limit: int = 50, before_id: int | None = None, q: str | None = None):
    return await respond(attachment_service.list_attachments(
        context.db, user_id=str(context.user.id), limit=limit, before_id=before_id, query=q,
    ))


@router.get("/files/{file_id}", response_model=AttachmentItem)
async def get_file(file_id: str, context: Context):
    return await respond(attachment_service.get_attachment(context.db, user_id=str(context.user.id), attachment_id=file_id))


@router.get("/files/{file_id}/download", response_class=Response)
async def download_file(file_id: str, context: Context) -> Response:
    try:
        content, name = await respond(attachment_service.download_attachment(
            context.db, user_id=context.user.id, attachment_id=file_id,
        ))
    except RuntimeError as exc:
        raise HTTPException(502, "附件读取失败") from exc
    response = download_response(content, name)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@router.patch("/files/{file_id}", response_model=AttachmentItem)
async def rename_file(file_id: str, payload: AttachmentRenameRequest, context: Context):
    return await respond(attachment_service.rename_attachment(
        context.db, user_id=str(context.user.id), attachment_id=file_id, file_name=payload.file_name,
    ))


@router.delete("/files/{file_id}", status_code=204, response_class=Response)
async def delete_file(file_id: str, context: Context):
    await respond(attachment_service.delete_attachment(context.db, user_id=str(context.user.id), attachment_id=file_id))
    return Response(status_code=204)
