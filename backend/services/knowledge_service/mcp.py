"""面向单库授权的只读工具。所有数据访问使用重新授权后的库与属主。"""

import asyncio
from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from backend.infrastructure.database.models import KnowledgeBase, KnowledgeMcpKey
from backend.infrastructure.storage.minio import get_storage
from backend.services.knowledge_service import operations as knowledge_service
from backend.services.knowledge_service.access import authorize
from backend.services.knowledge_service.agent_documents import MAX_MARKDOWN_BYTES
from backend.services.knowledge_service.connectors import connection
from backend.services.knowledge_service.documents import build_find_file_windows, build_open_file_window
from backend.services.knowledge_service.repositories import KnowledgeFileRepository
from backend.services.knowledge_service.schemas import KnowledgeSearchOptions

KEY_PREFIX = "kbmcp_"


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class ListBases(ToolInput):
    include_capabilities: bool = False


class Query(ToolInput):
    kb_id: str = Field(min_length=1, max_length=128)
    query_text: str = Field(min_length=1, max_length=2000)
    file_name: str | None = Field(default=None, max_length=512)


class SearchFile(ToolInput):
    kb_id: str | None = Field(default=None, min_length=1, max_length=128)
    kb_name: str | None = Field(default=None, min_length=1, max_length=255)
    query: str | None = Field(default=None, max_length=255)
    offset: int = Field(default=0, ge=0, le=2**31 - 1)
    limit: int = Field(default=300, ge=1, le=5000)


class Document(ToolInput):
    kb_id: str = Field(min_length=1, max_length=128)
    file_id: str = Field(min_length=1, max_length=128)


class OpenDocument(Document):
    line: int | None = Field(default=None, ge=1)
    offset: int | None = Field(default=None, ge=0)
    window_size: int = Field(default=1800, ge=1, le=2000)


class FindDocument(Document):
    patterns: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(min_length=1, max_length=20)
    use_regex: bool = False
    case_sensitive: bool = False
    max_windows: int = Field(default=5, ge=1, le=20)
    window_size: int = Field(default=80, ge=1, le=200)


TOOLS = {
    "list_kbs": (ListBases, "列出本密钥可读的知识库。include_capabilities=true 可查看文件能力。"),
    "query_kb": (Query, "用 list_kbs 的 kb_id 和 query_text 检索片段。可用 file_name 限制文件名。"),
    "search_file": (SearchFile, "按文件名关键词分页搜索已发布文件。kb_id、kb_name、query 至少提供一项。"),
    "find_kb_document": (FindDocument, "在已发布的本地文档内匹配关键词，返回带行号窗口。use_regex 可开启正则。"),
    "open_kb_document": (OpenDocument, "按行读取原文。line 从 1 开始，优先于 offset。继续时只传 next_offset 作 offset。"),
}


async def resolve_grant(db, digest: str) -> KnowledgeBase:
    row = (await db.execute(
        select(KnowledgeMcpKey.uid, KnowledgeMcpKey.kb_id).where(
            KnowledgeMcpKey.digest == digest, KnowledgeMcpKey.expires_at > datetime.now(UTC)
        )
    )).one_or_none()
    if not row:
        raise PermissionError
    base, _, _ = await authorize(db, row.uid, row.kb_id, manage=True)
    if base.status != "active":
        raise PermissionError
    return base


async def _query(db, base, request: Query):
    options = KnowledgeSearchOptions(file_name=request.file_name) if request.file_name else None
    response = await knowledge_service.search_chunks(
        db, uid=base.uid, kb_id=base.kb_id, query=request.query_text, options=options
    )
    fields = ("file_name", "score", "rerank_score", "chunk_index", "score_type")
    return {
        "kb_id": base.kb_id,
        "results": [
            {
                "id": hit["chunk_id"],
                "kb_id": base.kb_id,
                "file_id": hit["file_id"],
                "content": hit["content"],
                "metadata": {key: hit[key] for key in fields if key in hit},
            }
            for hit in response["hits"]
        ],
    }


async def _search_files(db, base, request: SearchFile):
    if not (request.query or request.kb_name or request.kb_id):
        raise ValueError
    if request.kb_name and request.kb_name != base.name:
        raise LookupError
    files = KnowledgeFileRepository(db).granted_documents(base)
    query = request.query or ""
    total = await files.count(query)
    rows = await files.search(query, request.offset, request.limit, details=True)
    return {
        "files": [
            {
                "kb_id": base.kb_id,
                "kb_name": base.name,
                "file_id": row.file_id,
                "filename": row.original_file_name,
                "file_type": row.content_type,
                "status": row.status,
                "file_size": row.file_size,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
            for row in rows
        ],
        "total": total,
        "offset": request.offset,
        "limit": request.limit,
        "has_more": request.offset + request.limit < total,
    }


async def _document(db, base, request: OpenDocument | FindDocument):
    file = {"kb_id": base.kb_id, "file_id": request.file_id}
    if isinstance(request, OpenDocument):
        offset = request.line - 1 if request.line else (request.offset or 0)
        if base.settings.get("kb_type") == "feishu":
            provider, config = connection(base)
            window = await provider.open_document(
                base.kb_id, request.file_id, config=config, offset=offset, limit=request.window_size
            )
            return {**file, **window}
    files = KnowledgeFileRepository(db).granted_documents(base)
    document = await files.document(request.file_id)
    if not document or not document.markdown_object_name:
        raise LookupError
    raw = await get_storage().adownload_file(
        "knowledgebases", document.markdown_object_name, max_bytes=MAX_MARKDOWN_BYTES
    )
    if isinstance(request, OpenDocument):
        window = await asyncio.to_thread(
            build_open_file_window, raw.decode("utf-8"), offset=offset, limit=request.window_size
        )
    else:
        window = await asyncio.to_thread(
            build_find_file_windows, raw.decode("utf-8"), **request.model_dump(exclude={"kb_id", "file_id"})
        )
    if document != await files.document(request.file_id):
        raise LookupError
    return {**file, **window}


async def run_tool(db, digest: str, name: str, arguments: dict):
    model, _ = TOOLS[name]
    request = model.model_validate(arguments)
    base = await resolve_grant(db, digest)
    local = base.settings.get("kb_type", "milvus") == "milvus"
    if isinstance(request, ListBases):
        item = {"kb_id": base.kb_id, "name": base.name, "description": base.description or "无描述"}
        if request.include_capabilities:
            item.update(supports_documents=local, supports_document_read=local or base.settings.get("kb_type") == "feishu")
        return [item]
    if request.kb_id is not None and request.kb_id != base.kb_id:
        raise LookupError
    initial_settings = base.settings
    if isinstance(request, Query):
        result = await _query(db, base, request)
    elif isinstance(request, OpenDocument) and base.settings.get("kb_type") == "feishu":
        result = await _document(db, base, request)
    elif not local:
        raise ValueError
    elif isinstance(request, SearchFile):
        result = await _search_files(db, base, request)
    else:
        result = await _document(db, base, request)
    # 检索、对象存储或外部连接可能较慢。返回前重新核验签发者、库配置、撤销与过期。
    current = await resolve_grant(db, digest)
    if current.settings != initial_settings:
        raise PermissionError
    return result
