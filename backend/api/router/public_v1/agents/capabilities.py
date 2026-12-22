"""会话协作树、文件上传与当前用户的文件管理。"""

from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.services.cooperation_sessions import session_tree
from backend.api.entities.attachment import (
    AttachmentItem,
    AttachmentListResponse,
    AttachmentRenameRequest,
    UploadedAttachmentResponse,
)
from backend.service import attachment_service
from backend.service.attachment_service import AttachmentUpload, upload_attachments
from backend.utils.auth import AuthenticatedUser

from .controllers import Context
from .responses import respond

router = APIRouter()

MAX_FILES_PER_REQUEST = 10
MAX_IMAGE_SIZE = 10 * 1024 * 1024
MAX_DOCUMENT_SIZE = 25 * 1024 * 1024

ALLOWED_IMAGE_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
    "image/bmp",
    "image/svg+xml",
}
ALLOWED_DOCUMENT_TYPES = {
    "application/pdf",
    "application/csv",
    "application/msword",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/xhtml+xml",
    "text/plain",
    "text/html",
    "text/markdown",
    "text/csv",
    "application/json",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
ALLOWED_IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".bmp",
    ".svg",
}
ALLOWED_DOCUMENT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".docx",
    ".html",
    ".htm",
    ".json",
    ".csv",
    ".xls",
    ".xlsx",
    ".pdf",
    ".pptx",
}


@router.get("/sessions/{session_id}/cooperation")
async def get_cooperation_tree(session_id: str, context: Context):
    root = await context.require_session(session_id)
    return {"members": await session_tree(context.db, root)}


@router.post("/files", status_code=201, response_model=list[UploadedAttachmentResponse])
async def upload_files(context: Context, files: list[UploadFile] = File(...)):
    return await _upload_attachments(db=context.db, files=files, current_user=context.user)


@router.get("/files", response_model=AttachmentListResponse)
async def list_files(context: Context, limit: int = 50, before_id: int | None = None, q: str | None = None):
    return await respond(attachment_service.list_attachments(
        context.db, user_id=str(context.user.id), limit=limit, before_id=before_id, query=q,
    ))


@router.get("/files/{file_id}", response_model=AttachmentItem)
async def get_file(file_id: str, context: Context):
    return await respond(attachment_service.get_attachment(context.db, user_id=str(context.user.id), attachment_id=file_id))


@router.patch("/files/{file_id}", response_model=AttachmentItem)
async def rename_file(file_id: str, payload: AttachmentRenameRequest, context: Context):
    return await respond(attachment_service.rename_attachment(
        context.db, user_id=str(context.user.id), attachment_id=file_id, file_name=payload.file_name,
    ))


@router.delete("/files/{file_id}", status_code=204, response_class=Response)
async def delete_file(file_id: str, context: Context):
    await respond(attachment_service.delete_attachment(context.db, user_id=str(context.user.id), attachment_id=file_id))
    return Response(status_code=204)


def _file_extension(filename: str | None) -> str:
    """获取文件后缀名。"""
    return Path(filename or "").suffix.lower()


def _is_allowed_file(
    *,
    filename: str | None,
    content_type: str,
    allowed_types: set[str],
    allowed_extensions: set[str],
) -> bool:
    """校验文件类型或后缀是否允许。"""
    extension = _file_extension(filename)
    return content_type in allowed_types or extension in allowed_extensions


async def _upload_attachments(
    *,
    db: AsyncSession,
    files: list[UploadFile],
    current_user: AuthenticatedUser,
) -> list[UploadedAttachmentResponse]:
    """校验上传内容，并把存储编排交给附件 Service。"""
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="至少需要上传一个文件。",
        )
    if len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"单次上传文件数量不能超过 {MAX_FILES_PER_REQUEST} 个。",
        )

    uploads: list[AttachmentUpload] = []
    for upload in files:
        content_type = (
            upload.content_type or "application/octet-stream"
        ).lower()
        if _is_allowed_file(
            filename=upload.filename,
            content_type=content_type,
            allowed_types=ALLOWED_IMAGE_TYPES,
            allowed_extensions=ALLOWED_IMAGE_EXTENSIONS,
        ):
            max_file_size = MAX_IMAGE_SIZE
        elif _is_allowed_file(
            filename=upload.filename,
            content_type=content_type,
            allowed_types=ALLOWED_DOCUMENT_TYPES,
            allowed_extensions=ALLOWED_DOCUMENT_EXTENSIONS,
        ):
            max_file_size = MAX_DOCUMENT_SIZE
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "不支持的附件文件类型: "
                    f"{upload.filename or '未知'}."
                ),
            )

        content = await upload.read(max_file_size + 1)
        if not content:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"文件 '{upload.filename or '未知'}' 内容为空。",
            )
        if len(content) > max_file_size:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"文件 '{upload.filename or '未知'}' 大小超过限制。",
            )

        uploads.append(
            AttachmentUpload(
                file_name=upload.filename or "file",
                content_type=content_type,
                content=content,
            )
        )

    responses = await upload_attachments(
        db,
        user_id=int(current_user.id),
        uploads=uploads,
    )
    return [
        UploadedAttachmentResponse(**response)
        for response in responses
    ]
