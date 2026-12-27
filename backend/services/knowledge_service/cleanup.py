"""只在清理行上持锁。各外部存储分别重试，重复删除已不存在的对象也视为完成。"""

import asyncio
from datetime import UTC, datetime, timedelta

from backend.infrastructure.observability import logger
from backend.infrastructure.storage.minio import get_storage
from backend.services.knowledge_service import operations as knowledge_service
from backend.services.knowledge_service.factory import KnowledgeFactory
from backend.services.knowledge_service.imports import expire_stage
from backend.services.knowledge_service.repositories.knowledge_cleanup_repository import claim_cleanup
from backend.services.knowledge_service.store.neo4j.neo4j_store import get_graph_store


async def _remove(kind, payload):
    match kind:
        case "prefix":
            await get_storage().adelete_objects_by_prefix(knowledge_service._KNOWLEDGE_BUCKET, payload["prefix"])
        case "object":
            await get_storage().adelete_file(knowledge_service._KNOWLEDGE_BUCKET, payload["name"])
        case "collection":
            await KnowledgeFactory.create("milvus").drop_collection(**payload)
        case "vectors":
            await KnowledgeFactory.create("milvus").delete(**payload)
        case "graph":
            if "file_id" in payload:
                await get_graph_store().delete_by_file(**payload)
            else:
                await get_graph_store().delete_by_kb(**payload)
        case _:
            raise ValueError(f"未知的知识清理类型 {kind}")


async def cleanup_once(db):
    row = await claim_cleanup(db)
    if row is None:
        return await expire_stage(db)
    try:
        async with asyncio.timeout(60):
            await _remove(row.kind, row.payload)
    except Exception as exc:
        row.attempts += 1
        row.available_at = datetime.now(UTC) + timedelta(seconds=min(3600, 5 * 2 ** min(row.attempts, 10)))
        row.last_error = str(exc)[:1000] or type(exc).__name__
        logger.exception("外部清理失败，将重试：id=%s kind=%s", row.id, row.kind)
    else:
        await db.delete(row)
    await db.commit()
    return True
