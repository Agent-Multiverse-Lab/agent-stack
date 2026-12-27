from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from minio.error import S3Error
from sqlalchemy.ext.asyncio import AsyncSession
from urllib3.exceptions import HTTPError

from backend.infrastructure.database.models import Attachment
from backend.infrastructure.observability import logger
from backend.infrastructure.storage.minio import ATTACHMENT_BUCKET_NAME, get_storage
from backend.services.agent_service.repositories import AttachmentRepository, MessageAttachmentRepository
from backend.services.workspace_service import WORKSPACE_PATH, open_workdir

MAX_DOCUMENT_SIZE = 25 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class AttachmentUpload:
    """一个已经通过 HTTP 校验、等待上传的附件。"""

    file_name: str
    content_type: str
    content: bytes


def build_attachment_object_name(file_id: str) -> str:
    """构建尚未归入 Thread 的附件对象名。"""
    return f"save/attachments/{file_id}"


def build_thread_attachment_object_name(thread_id: str, file_id: str) -> str:
    """构建 Thread 级附件对象名。"""
    return f"save/{thread_id}/attachments/{file_id}"


async def upload_attachments(
    db: AsyncSession,
    *,
    user_id: int | str,
    uploads: Sequence[AttachmentUpload],
) -> list[dict[str, object]]:
    """上传对象并创建正式 Attachment 记录。"""
    storage = get_storage()
    repository = AttachmentRepository(db)
    uploaded_object_names: list[str] = []
    responses: list[dict[str, object]] = []

    try:
        for upload in uploads:
            file_id = str(uuid4())
            object_name = build_attachment_object_name(file_id)
            await storage.aupload_file(
                ATTACHMENT_BUCKET_NAME,
                object_name,
                upload.content,
                upload.content_type,
            )
            uploaded_object_names.append(object_name)

            attachment = await repository.create_attachment(
                file_id=file_id,
                user_id=user_id,
                file_name=upload.file_name,
                content_type=upload.content_type,
                file_size=len(upload.content),
                object_name=object_name,
            )
            access_url = await storage.create_file_access_url(
                ATTACHMENT_BUCKET_NAME,
                object_name,
            )
            responses.append(
                {
                    "file_id": str(attachment.file_id),
                    "file_name": upload.file_name,
                    "content_type": upload.content_type,
                    "file_size": len(upload.content),
                    "bucket_name": ATTACHMENT_BUCKET_NAME,
                    "object_name": object_name,
                    "access_url": access_url,
                }
            )

        await db.commit()
        return responses
    except Exception:
        await db.rollback()
        await _delete_objects(uploaded_object_names)
        logger.exception("附件上传失败：user_id=%s", user_id)
        raise


def attachment_file_ids(msg_metadata: dict[str, Any]) -> list[str]:
    """校验并按首次出现顺序返回附件 UUID4。"""
    values = msg_metadata.get("attachment_file_ids", [])
    if values is None:
        return []
    if not isinstance(values, list):
        raise ValueError("msg_metadata.attachment_file_ids 必须是列表")

    file_ids: list[str] = []
    seen: set[str] = set()
    for value in values:
        try:
            parsed = UUID(value) if isinstance(value, str) else None
        except ValueError as exc:
            raise ValueError("attachment_file_ids 必须是 UUID4") from exc
        if parsed is None or parsed.version != 4:
            raise ValueError("attachment_file_ids 必须是 UUID4")

        file_id = str(parsed)
        if file_id not in seen:
            seen.add(file_id)
            file_ids.append(file_id)
    return file_ids


async def prepare_message_attachments(
    db: AsyncSession,
    *,
    user_id: int | str,
    thread_id: str,
    file_ids: Sequence[str],
) -> tuple[list[Attachment], list[tuple[str, str]]]:
    """校验附件归属，并复制仍在暂存位置的对象。"""
    if not file_ids:
        return [], []

    repository = AttachmentRepository(db)
    rows = await repository.list_by_file_ids_for_user(
        file_ids=file_ids,
        user_id=user_id,
    )
    attachments_by_file_id = {
        str(attachment.file_id): attachment for attachment in rows
    }
    if len(attachments_by_file_id) != len(file_ids):
        raise LookupError("附件不存在、已删除或不属于当前用户")

    attachments = [attachments_by_file_id[file_id] for file_id in file_ids]
    copied_objects: list[tuple[str, str]] = []
    storage = get_storage()
    try:
        for attachment in attachments:
            source_object_name = str(attachment.object_name)
            pending_object_name = build_attachment_object_name(
                str(attachment.file_id)
            )
            if source_object_name != pending_object_name:
                continue

            target_object_name = build_thread_attachment_object_name(
                thread_id,
                str(attachment.file_id),
            )
            await storage.acopy_file(
                ATTACHMENT_BUCKET_NAME,
                source_object_name,
                target_object_name,
            )
            copied_objects.append((source_object_name, target_object_name))
            await repository.update_object_name(
                attachment,
                object_name=target_object_name,
            )
    except Exception:
        await delete_copied_targets(copied_objects)
        raise

    return attachments, copied_objects


async def delete_copied_sources(
    copied_objects: Sequence[tuple[str, str]],
) -> None:
    """数据库提交后删除已经迁移成功的源对象。"""
    await _delete_objects([source for source, _ in copied_objects])


async def delete_copied_targets(
    copied_objects: Sequence[tuple[str, str]],
) -> None:
    """数据库回滚时删除新复制的目标对象。"""
    await _delete_objects([target for _, target in copied_objects])


async def _delete_objects(object_names: Sequence[str]) -> None:
    storage = get_storage()
    for object_name in object_names:
        try:
            await storage.adelete_file(ATTACHMENT_BUCKET_NAME, object_name)
        except Exception:
            logger.exception(
                "附件对象清理失败：bucket_name=%s object_name=%s",
                ATTACHMENT_BUCKET_NAME,
                object_name,
            )


async def list_attachments(
    db: AsyncSession,
    *,
    user_id: int | str,
    limit: int = 50,
    before_id: int | None = None,
    query: str | None = None,
) -> dict[str, Any]:
    """分页列出当前用户正式且未删除的附件。"""
    if not 1 <= limit <= 100:
        raise ValueError("limit 必须在 1 到 100 之间")
    if before_id is not None and before_id <= 0:
        raise ValueError("before_id 必须是正整数")

    query_text = query.strip() if query is not None else None
    if query is not None and not query_text:
        raise ValueError("查询词不能为空")

    attachments = await AttachmentRepository(
        db
    ).list_attachments_for_user(
        user_id=user_id,
        limit=limit + 1,
        before_id=before_id,
        query=query_text,
    )
    has_more = len(attachments) > limit
    page = attachments[:limit]
    return {
        "items": [
            await _attachment_payload(attachment)
            for attachment in page
        ],
        "next_before_id": int(page[-1].id) if has_more and page else None,
    }


async def get_attachment(
    db: AsyncSession,
    *,
    user_id: int | str,
    attachment_id: str,
) -> dict[str, Any]:
    """读取当前用户的一个正式附件。"""
    attachment = await _require_attachment(
        AttachmentRepository(db),
        user_id,
        attachment_id,
    )
    return await _attachment_payload(attachment)


async def download_attachment(
    db: AsyncSession,
    *,
    user_id: int | str,
    attachment_id: str,
) -> tuple[bytes, str]:
    """根据归属和最新对象位置读取附件，发送前后的 file_id 保持一致。"""
    attachment = await _require_attachment(AttachmentRepository(db), user_id, attachment_id)
    size = int(attachment.file_size)
    if not 0 < size <= MAX_DOCUMENT_SIZE:
        raise ValueError("附件大小无效")
    try:
        content = await get_storage().adownload_file(
            ATTACHMENT_BUCKET_NAME, str(attachment.object_name), max_bytes=size,
        )
    except (S3Error, HTTPError, OSError) as exc:
        if isinstance(exc, S3Error) and exc.code in {"NoSuchKey", "NoSuchObject"}:
            raise LookupError("附件不存在或已删除") from exc
        raise RuntimeError("附件读取失败") from exc
    if len(content) != size:
        raise ValueError("附件大小不匹配")
    return content, str(attachment.file_name)


async def rename_attachment(
    db: AsyncSession,
    *,
    user_id: int | str,
    attachment_id: str,
    file_name: str,
) -> dict[str, Any]:
    """修改附件展示文件名，但不移动 RustFS 对象。"""
    normalized_name = file_name.strip()
    if not normalized_name:
        raise ValueError("附件文件名不能为空")
    if len(normalized_name) > 255:
        raise ValueError("附件文件名不能超过 255 个字符")
    if "/" in normalized_name or chr(92) in normalized_name:
        raise ValueError("附件文件名不能包含路径")

    repository = AttachmentRepository(db)
    attachment = await _require_attachment(
        repository,
        user_id,
        attachment_id,
    )
    if _suffix(normalized_name) != _suffix(str(attachment.file_name)):
        raise ValueError("附件改名不能修改文件后缀")

    attachment = await repository.update_file_name(
        attachment,
        file_name=normalized_name,
    )
    return await _attachment_payload(attachment)


async def delete_attachment(
    db: AsyncSession,
    *,
    user_id: int | str,
    attachment_id: str,
) -> None:
    """软删除当前用户的正式附件。"""
    repository = AttachmentRepository(db)
    attachment = await _require_attachment(
        repository,
        user_id,
        attachment_id,
    )
    await repository.soft_delete_attachment(attachment)


async def _require_attachment(
    repository: AttachmentRepository,
    user_id: int | str,
    attachment_id: str,
) -> Attachment:
    try:
        parsed_file_id = UUID(attachment_id)
    except (TypeError, ValueError) as exc:
        raise LookupError("附件不存在或已删除") from exc
    if parsed_file_id.version != 4:
        raise LookupError("附件不存在或已删除")

    attachment = await repository.get_attachment_by_file_id_for_user(
        file_id=str(parsed_file_id),
        user_id=user_id,
    )
    if attachment is None:
        raise LookupError("附件不存在或已删除")
    return attachment


async def _attachment_payload(
    attachment: Attachment,
) -> dict[str, Any]:
    access_url = await get_storage().create_file_access_url(
        ATTACHMENT_BUCKET_NAME,
        str(attachment.object_name),
    )
    content_type = str(attachment.content_type)
    if content_type.startswith("image/"):
        category = "image"
    elif content_type.startswith(("application/", "text/")):
        category = "document"
    else:
        category = "other"

    return {
        "file_id": str(attachment.file_id),
        "file_name": str(attachment.file_name),
        "suffix": _suffix(str(attachment.file_name)),
        "content_type": content_type,
        "file_size": int(attachment.file_size),
        "category": category,
        "access_url": access_url,
        "created_at": attachment.created_at,
        "updated_at": attachment.updated_at,
    }


def _suffix(file_name: str) -> str:
    """返回规范化的小写文件后缀。"""
    return Path(file_name).suffix.lower()


async def materialize_attachments(
    db: AsyncSession, *, uid: str, user_id: int, message_id: int, file_ids: Sequence[str], workdir: str,
) -> list[str]:
    """只将已提交消息关联的附件放进项目。文件 ID 避免跨会话同名覆盖。"""
    rows = await MessageAttachmentRepository(db).list_attachments_by_message_ids([message_id])
    attachments = [attachment for _, attachment in rows if attachment.user_id == user_id and attachment.deleted_at is None]
    if [str(item.file_id) for item in attachments] != list(file_ids):
        raise ValueError("附件不可用，请重新上传")
    files = await asyncio.to_thread(open_workdir, uid, workdir)
    paths = []
    for item in attachments:
        data = await get_storage().adownload_file(ATTACHMENT_BUCKET_NAME, str(item.object_name))
        if len(data) != item.file_size:
            raise ValueError("附件内容不完整")
        directory = f"{WORKSPACE_PATH}/uploads/{UUID(str(item.file_id))}"
        path = f"{directory}/{item.file_name}"
        try:
            await asyncio.to_thread(files.upload, directory, str(item.file_name), data, parents=True, create_only=True)
        except FileExistsError:
            if await asyncio.to_thread(files.download, path) != data:
                raise ValueError("工作区中的同名附件已修改，请重新上传") from None
        paths.append(path)
    return paths
