"""会话附件的上传限制和内容校验。"""

from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from backend.service.attachment_service import AttachmentUpload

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


async def prepare_attachment_uploads(files: list[UploadFile]) -> list[AttachmentUpload]:
    """按文件类型限制读取大小，全部校验通过后再交给附件服务。"""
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

    return uploads
