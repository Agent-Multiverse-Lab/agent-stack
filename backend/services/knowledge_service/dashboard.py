"""管理员数据总览的知识库存量与新增统计。"""

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import KnowledgeBase, KnowledgeChunk, KnowledgeFile

# 只用固定分类作为分组键，避免未知后缀、无扩展名的文件或连接器配置进入结果。
_BASE_TYPES = {"milvus": "Milvus", "dify": "Dify", "feishu": "Feishu", "notion": "Notion"}
_FILE_TYPES = {
    "PDF": ("pdf",),
    "Markdown": ("md", "markdown"),
    "Word": ("docx", "doc"),
    "Excel": ("xlsx", "xls"),
    "PowerPoint": ("pptx", "ppt"),
    "TXT": ("txt",),
    "CSV": ("csv",),
    "HTML": ("html", "htm"),
    "JSON": ("json", "jsonl"),
    "PNG": ("png",),
    "JPEG": ("jpeg", "jpg"),
    "GIF": ("gif",),
    "WebP": ("webp",),
    "BMP": ("bmp",),
    "TIFF": ("tiff", "tif"),
    "ZIP": ("zip",),
}


class KnowledgeStats(BaseModel):
    total_knowledge_bases: int
    total_files: int
    total_storage_size: int
    total_chunks: int
    new_knowledge_bases: int
    new_files: int
    file_type_distribution: dict[str, int]
    knowledge_bases_by_type: dict[str, int]


async def knowledge_stats(db: AsyncSession, start: datetime, end: datetime) -> KnowledgeStats:
    """统计当前仍存在的记录，新增数按创建时间落在 [start, end) 计。"""
    kind = func.lower(func.coalesce(KnowledgeBase.settings["kb_type"].as_string(), "milvus"))
    base_type = case(_BASE_TYPES, value=kind, else_="Other").label("base_type")
    bases = select(
        base_type,
        func.count().label("total"),
        func.count().filter(KnowledgeBase.created_at >= start, KnowledgeBase.created_at < end).label("added"),
    ).group_by("base_type")
    filename = func.lower(KnowledgeFile.original_file_name)
    file_type = case(
        *((filename.like(f"%.{ext}"), label) for label, extensions in _FILE_TYPES.items() for ext in extensions),
        else_="Other",
    ).label("file_type")
    files = select(
        file_type,
        func.count().label("total"),
        func.sum(KnowledgeFile.file_size).label("size"),
        func.count().filter(KnowledgeFile.created_at >= start, KnowledgeFile.created_at < end).label("added"),
    ).group_by("file_type")

    # 与知识库目录的已发布口径一致。单独计数，文件大小不因多分块而重复。
    chunks = (
        select(func.count())
        .select_from(KnowledgeChunk)
        .join(KnowledgeFile, KnowledgeChunk.file_id == KnowledgeFile.file_id)
        .where(
            KnowledgeChunk.kb_id == KnowledgeFile.kb_id,
            KnowledgeChunk.generation == KnowledgeFile.index_generation,
            KnowledgeFile.status.in_(["indexed", "extracting", "extracted"]),
        )
    )
    base_rows = (await db.execute(bases)).all()
    file_rows = (await db.execute(files)).all()
    return KnowledgeStats(
        total_knowledge_bases=sum(row.total for row in base_rows),
        total_files=sum(row.total for row in file_rows),
        total_storage_size=sum(row.size for row in file_rows),
        total_chunks=(await db.execute(chunks)).scalar_one(),
        new_knowledge_bases=sum(row.added for row in base_rows),
        new_files=sum(row.added for row in file_rows),
        file_type_distribution={row.file_type: row.total for row in file_rows},
        knowledge_bases_by_type={row.base_type: row.total for row in base_rows},
    )
