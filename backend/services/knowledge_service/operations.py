"""知识库向量化、检索重排与存储用例。"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config as sys_config
from backend.infrastructure.database.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeEmbeddingBinding,
    KnowledgeFile,
)
from backend.infrastructure.observability import logger
from backend.infrastructure.storage.minio import get_storage, sanitize_filename
from backend.services.knowledge_service.agent_documents import MAX_MARKDOWN_BYTES, document_window, validate_window
from backend.services.knowledge_service.base import KnowledgeRecord
from backend.services.knowledge_service.chunking.presets import resolve_chunk_processing_params
from backend.services.knowledge_service.chunking.ragflow_like.nlp import count_tokens
from backend.services.knowledge_service.embedding import EmbeddingService
from backend.services.knowledge_service.errors import KnowledgeConflict
from backend.services.knowledge_service.factory import KnowledgeFactory
from backend.services.knowledge_service.flow import Pipeline
from backend.services.knowledge_service.flow.index_markdown import index_document
from backend.services.knowledge_service.flow.parser import Parser
from backend.services.knowledge_service.graph import GraphEntity, GraphExtractionResult, GraphExtractor
from backend.services.knowledge_service.parsing import is_supported_file_extension
from backend.services.knowledge_service.parsing.hosted import asset_prefix, convert
from backend.services.knowledge_service.repositories import (
    KnowledgeBaseRepository,
    KnowledgeEmbeddingBindingRepository,
    KnowledgeFileRepository,
)
from backend.services.knowledge_service.repositories.knowledge_cleanup_repository import enqueue_cleanup, restore_cleanup
from backend.services.knowledge_service.repositories.knowledge_workspace_repository import KnowledgeWorkspaceRepository, translate_name_conflict
from backend.services.knowledge_service.repositories.task_repository import LeaseLost, TaskLease
from backend.services.knowledge_service.retrieval import apply_score_policy, highlights, source_for, text_filter, validate_retrieval
from backend.services.knowledge_service.schemas import KnowledgeSearchOptions, KnowledgeSettings
from backend.services.knowledge_service.store.milvus.milvus import MilvusKnowledge
from backend.services.knowledge_service.store.neo4j.neo4j_store import Neo4jGraphStore, get_graph_store
from backend.services.knowledge_service.tasks import check_revision, guard_manual_operation, stage_task
from backend.services.model_service import (
    RerankDocument,
    get_enabled_model,
    list_models,
    load_chat_model,
    load_embedding_model,
    load_reranker,
)

_KNOWLEDGE_BUCKET = "knowledgebases"
_ENTITY_COLLECTION_PREFIX = "kge_"
_ENTITY_DEDUPE_THRESHOLD = 0.92
_CITATION_EXCERPT_CHARS = 300

_CHAT_SYSTEM_PROMPT = "你是知识库问答助手。只能根据提供的检索片段回答用户问题，禁止编造片段中没有的信息。回答使用中文，条理清晰。引用片段内容时，在相关句末标注片段编号，例如[1]、[2]。如果片段信息不足以回答，请明确说明。"
_CHAT_NO_ANSWER = "知识库中未找到与问题相关的内容。"


async def create_knowledge_base(
    db: AsyncSession,
    *,
    uid: str,
    name: str,
    description: str = "",
    embedding_model_spec: str | None = None,
    settings: dict | None = None,
) -> KnowledgeBase:
    """创建用户知识库。"""
    normalized_name = name.strip()
    if not normalized_name:
        raise ValueError("知识库名称不能为空")

    if embedding_model_spec:
        model = await get_enabled_model(db, embedding_model_spec, category="embedding")
        embedding_model_spec = model.model_ref
    async with translate_name_conflict(db):
        knowledge_base = await KnowledgeBaseRepository(db).create(
            kb_id=uuid4().hex,
            uid=uid,
            name=normalized_name,
            description=description.strip(),
        )
        knowledge_base.settings = dict(settings or {"chunk_preset_id": "general"})
        if embedding_model_spec:
            knowledge_base.settings = {**knowledge_base.settings, "embedding_model_spec": embedding_model_spec, "_locked_model": embedding_model_spec}
        await db.commit()
    return knowledge_base


async def _discard_failed_upload(db, storage, uid, kb_id, file_id, name):
    await db.rollback()
    # 提交回执丢失时先查实际引用，不能误删已经发布的文件或修订。
    current = await KnowledgeFileRepository(db).get_for_user(uid=uid, kb_id=kb_id, file_id=file_id)
    if current and name in {current.original_object_name, current.markdown_object_name}:
        return
    try:
        await storage.adelete_file(_KNOWLEDGE_BUCKET, name)
    except Exception:
        # 不让存储故障掩盖原来的同名、版本冲突或目录已删除错误。
        enqueue_cleanup(db, "object", name=name)
        await db.commit()


async def upload_file(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    file_name: str,
    content: bytes,
    content_type: str | None = None,
    folder_id: str | None = None,
    parse_task_id: str | None = None,
    auto_index: bool | None = None,
) -> KnowledgeFile:
    """上传知识库原文件并创建独立文件记录。"""
    knowledge_base = await KnowledgeBaseRepository(db).get_for_user(
        uid=uid,
        kb_id=kb_id,
    )
    if knowledge_base is None:
        raise LookupError(f"知识库不存在：{kb_id}")
    await KnowledgeWorkspaceRepository(db).folder(kb_id, folder_id)
    defaults = getattr(knowledge_base, "settings", {}) or {}
    if defaults.get("kb_type", "milvus") != "milvus":
        raise ValueError("只读知识库不支持上传")
    if len(content) > 100 * 1024 * 1024:
        raise ValueError("文件超过 100 MiB")
    if not content:
        raise ValueError("知识文件内容不能为空")

    file_name = file_name.strip()
    if not file_name or len(file_name) > 512 or any(c in file_name for c in ("/", "\\", "\x00")):
        raise ValueError("无效的文件名")
    if not Parser().supports(file_name) and not is_supported_file_extension(file_name):
        raise ValueError("不支持的文件类型")
    normalized_name = sanitize_filename(file_name)
    file_id = uuid4().hex
    root = f"knowledge-files/{uid}/{kb_id}/{file_id}"
    original_object_name = f"{root}/original/{normalized_name}"
    storage = get_storage()

    await storage.aupload_file(
        _KNOWLEDGE_BUCKET,
        original_object_name,
        content,
        content_type or "application/octet-stream",
    )
    try:
        # 上传不占目录锁。发布前按库、目录的顺序重新确认归属，防止目录已被移除。
        if await KnowledgeBaseRepository(db).get_for_user(uid=uid, kb_id=kb_id, lock=True) is None:
            raise LookupError("知识库不存在")
        await KnowledgeWorkspaceRepository(db).folder(kb_id, folder_id)
        async with translate_name_conflict(db):
            knowledge_file = await KnowledgeFileRepository(db).create(
                file_id=file_id,
                kb_id=kb_id,
                original_file_name=file_name,
                original_object_name=original_object_name,
                content_type=content_type or "application/octet-stream",
                file_size=len(content),
                folder_id=folder_id,
                content_hash=sha256(content).hexdigest(),
                processing_params={"original_filename": file_name, **{k: defaults[k] for k in ("parser_method", "chunk_preset_id", "chunk_parser_config", "ocr_engine", "html_text_only") if k in defaults}},
            )
            if parse_task_id is not None:
                stage_task(
                    db,
                    uid,
                    kb_id,
                    "parse",
                    {"file_ids": [file_id], "file_names": {file_id: file_name}, "auto_index": defaults.get("auto_index", False) if auto_index is None else auto_index},
                    task_id=parse_task_id,
                )
            await db.commit()
    except Exception:
        await _discard_failed_upload(db, storage, uid, kb_id, file_id, original_object_name)
        raise
    return knowledge_file


def _complete_file(task, file, **details):
    """和文件终态一起提交，进程退出后接管方能跳过已发布的文件。"""
    file.processing_task_id = None
    file.error_message = None
    task.results = [*task.results, {"file_id": file.file_id, "success": True, **details}]


async def _fail_file(db, lease, uid, kb_id, file_id, operation, status, exc):
    await db.rollback()
    task, file = await lease.file(db, uid, kb_id, file_id, operation)
    file.status, file.processing_task_id = status, None
    file.error_message = str(exc)[:2000] or type(exc).__name__
    task.results = [*task.results, {"file_id": file_id, "success": False, "error": file.error_message[:1000]}]
    await db.commit()


async def _replace_markdown(db, uid, file, object_name, *, previously_indexed):
    if file.markdown_object_name:
        enqueue_cleanup(db, "object", name=file.markdown_object_name)
    if previously_indexed:
        binding = await _require_binding(db, uid, file.kb_id)
        _discard_generation(db, binding.collection_name, file.index_generation or file.file_id)
        if (getattr(file, "processing_params", None) or {}).get("_chunks"):
            enqueue_cleanup(db, "graph", kb_id=file.kb_id, file_id=file.file_id, generation=file.index_generation)
            collection = _entity_collection_name(uid, file.kb_id)
            for name in (collection, collection + "_triple"):
                _discard_generation(db, name, file.index_generation)
        elif previously_indexed == "extracted":
            # 旧实体没有代次前缀，先清理旧投影，避免迟到的删除命中新图。
            await get_graph_store().delete_by_file(kb_id=file.kb_id, file_id=file.file_id)
            await _get_knowledge("milvus").delete(collection_name=_entity_collection_name(uid, file.kb_id), filter=f'file_id == "{file.file_id}"')
    if (getattr(file, "processing_params", None) or {}).get("_chunks"):
        await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.file_id == file.file_id))
        file.processing_params = {k: v for k, v in file.processing_params.items() if k not in {"_chunks", "_token_count"}}
    file.markdown_object_name = object_name
    file.markdown_revision += 1
    file.index_generation = None
    file.status, file.error_message = "parsed", None


def _discard_generation(db, collection_name, generation, *, token=None):
    return enqueue_cleanup(
        db, "vectors", collection_name=collection_name, filter=f'id like "{generation}:%"', wait_for_token=token
    )


async def _lock_for_publication(db, lease, uid, kb_id, file_id, operation, provisional):
    try:
        return await lease.file(db, uid, kb_id, file_id, operation)
    except (LeaseLost, LookupError):
        await restore_cleanup(db, provisional)
        raise


async def parse_file(db: AsyncSession, *, uid: str, kb_id: str, file_id: str, lease: TaskLease):
    """解析到独立对象，确认租约和修订后发布。"""
    task, file = await lease.file(db, uid, kb_id, file_id, "parse", start=True)
    if "expected_revision" in task.payload:
        check_revision(file, task.payload["expected_revision"])
    elif file.status not in {"uploaded", "failed"}:
        raise ValueError(f"知识文件当前状态不允许解析：{file.status}")
    failure_status = task.payload.get("source_status", "failed")
    file.status, file.error_message, task.stage = "parsing", None, "downloading"
    name = f"knowledge-files/{uid}/{kb_id}/{file_id}/parsed/{uuid4().hex}.md"
    provisional = enqueue_cleanup(db, "object", name=name, wait_for_token=lease.token)
    await db.commit()
    assets_guard = old_assets = None
    try:
        storage = get_storage()
        params = {**(getattr(file, "processing_params", None) or {}), **task.payload.get("params", {})}
        markdown = task.payload.get("content")
        if markdown is None:
            content = await storage.adownload_file(_KNOWLEDGE_BUCKET, file.original_object_name)
            await lease.progress(db, "parsing")
            filename = params.get("original_filename", file.original_file_name)
            old_assets = params.pop("_assets", None)
            if params.get("original_filename") and is_supported_file_extension(filename):
                group = uuid4().hex
                prefix = asset_prefix(uid, kb_id, file_id, group)
                tokens = []

                async def upload(token, data):
                    nonlocal assets_guard
                    if not assets_guard:
                        assets_guard = enqueue_cleanup(db, "prefix", prefix=prefix, wait_for_token=lease.token)
                        await lease.progress(db, "assets")
                    await storage.aupload_file(_KNOWLEDGE_BUCKET, prefix + token, data, "application/octet-stream")
                    tokens.append(token)

                markdown = await convert(content, filename, kb_id, file_id, params, upload)
                if tokens:
                    params["_assets"] = {"group": group, "tokens": tokens}
            else:
                pipeline = Pipeline(parser=Parser(parser_method="ocr")) if params.get("parser_method") == "ocr" else Pipeline()
                document = await pipeline.parse_document(content, file_name=filename)
                markdown = document.markdown
        if not markdown.strip():
            raise ValueError("Parser 未生成有效 Markdown")
        await lease.progress(db, "saving")
        await storage.aupload_file(_KNOWLEDGE_BUCKET, name, markdown.encode(), "text/markdown")
        task, file = await _lock_for_publication(db, lease, uid, kb_id, file_id, "parse", provisional)
        if task.payload.get("expected_revision", file.markdown_revision) != file.markdown_revision:
            raise ValueError("修订已失效")
        if assets_guard:
            await db.delete(assets_guard)
        if "content" not in task.payload and old_assets:
            enqueue_cleanup(db, "prefix", prefix=asset_prefix(uid, kb_id, file_id, old_assets["group"]))
        file.processing_params = params
        await _replace_markdown(db, uid, file, name, previously_indexed=failure_status if failure_status in {"indexed", "extracted"} else None)
        await db.delete(provisional)
        if task.payload.get("auto_index"):
            file.processing_task_id = None
            task.payload = {**task.payload, "parsed_ids": [*task.payload.get("parsed_ids", []), file_id]}
        else:
            _complete_file(task, file, revision=file.markdown_revision)
        if "content" in task.payload:
            task.payload = {k: v for k, v in task.payload.items() if k != "content"}
        await db.commit()
        return file
    except LeaseLost:
        if assets_guard is not None:
            await restore_cleanup(db, assets_guard)
        raise
    except Exception as exc:
        await _fail_file(db, lease, uid, kb_id, file_id, "parse", failure_status, exc)
        raise


async def save_markdown(db, *, uid, kb_id, file_id, markdown, expected_revision):
    if not markdown.strip():
        raise ValueError("Markdown 不能为空")
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id)
    check_revision((await repo.files(kb_id, [file_id]))[0], expected_revision)
    name = f"knowledge-files/{uid}/{kb_id}/{file_id}/parsed/{uuid4().hex}.md"
    storage = get_storage()
    await storage.aupload_file(_KNOWLEDGE_BUCKET, name, markdown.encode(), "text/markdown")
    try:
        await guard_manual_operation(db, uid, kb_id, file_id)
        file = (await repo.files(kb_id, [file_id], lock=True))[0]
        check_revision(file, expected_revision)
        await _replace_markdown(db, uid, file, name, previously_indexed=file.status if file.status in {"indexed", "extracted"} else None)
        await db.commit()
    except Exception:
        await _discard_failed_upload(db, storage, uid, kb_id, file_id, name)
        raise
    return {"file_id": file_id, "revision": file.markdown_revision, "markdown": markdown}


async def _index_binding(db, uid, kb_id, file_id, lease, spec, dimension, batch_size):
    # 首次入库的多个文件可以并行计算向量，绑定模型时才串行。
    base = await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id, lock=True)
    await lease.file(db, uid, kb_id, file_id, "index")
    bindings = KnowledgeEmbeddingBindingRepository(db)
    binding = await bindings.get(uid=uid, kb_id=kb_id)
    if binding is None:
        requested = KnowledgeSettings.model_validate(base.settings).embedding_model_spec
        if requested and requested != spec:
            raise ValueError("入库期间 Embedding 配置已改变，请重试")
        # 先在同库互斥区内建集合，避免并行首批文件同时建表。大批向量写入在锁外。
        name = _collection_name(uid, kb_id)
        await _get_knowledge("milvus").ensure_chunk_collection(name, dimension)
        binding = await bindings.create(
            uid=uid,
            kb_id=kb_id,
            collection_name=name,
            embedding_model_spec=spec,
            embedding_dimension=dimension,
            embedding_batch_size=batch_size,
        )
    elif (binding.embedding_model_spec, binding.embedding_dimension) != (spec, dimension):
        raise ValueError("向量与知识库绑定的模型或维度不匹配")
    return binding


async def index_file(db: AsyncSession, *, uid: str, kb_id: str, file_id: str, lease: TaskLease):
    """业务 chunk_id 保持稳定，物理主键每次领取独立分配。"""
    task, file = await lease.file(db, uid, kb_id, file_id, "index", start=True)
    if file.status != "parsed" or not file.markdown_object_name:
        raise ValueError("只有已解析且具有 Markdown 的文件可以执行索引")
    settings = await _workspace_settings(db, uid, kb_id)
    file.status, file.error_message, task.stage = "indexing", None, "chunking"
    await db.commit()
    try:
        markdown = await get_storage().adownload_file(_KNOWLEDGE_BUCKET, file.markdown_object_name)
        current = await KnowledgeEmbeddingBindingRepository(db).get(uid=uid, kb_id=kb_id)
        embedding, spec, batch_size = await _create_embedding_service(
            db,
            current.embedding_model_spec if current else settings.embedding_model_spec,
            expected_dimension=current.embedding_dimension if current else None,
            batch_size=current.embedding_batch_size if current else None,
        )
        params = getattr(task, "payload", {}).get("params", {})
        file_params = getattr(file, "processing_params", None) or {}
        if params.get("chunk_preset_id") or file_params.get("chunk_preset_id") or settings.chunk_preset_id:
            from backend.services.knowledge_service.chunking.dispatcher import chunk_markdown
            from backend.services.knowledge_service.flow.types import DocumentChunk

            config = resolve_chunk_processing_params(settings.model_dump(), file_params, params)
            loop = asyncio.get_running_loop()

            def embed(sentences):
                return asyncio.run_coroutine_threadsafe(embedding.embed_texts(sentences), loop).result()

            rows = await asyncio.to_thread(chunk_markdown, markdown.decode("utf-8-sig"), file_id, file.original_file_name, config, embed_fn=embed)
            chunks = [DocumentChunk(text=row["content"], metadata={key: row[key] for key in ("start_line", "end_line", "start_char_pos", "end_char_pos")}) for row in rows]
        else:
            pipeline = Pipeline()
            document = await asyncio.to_thread(index_document, markdown)
            chunks = await asyncio.to_thread(
                pipeline.chunk_document,
                document,
                chunker=settings.chunker,
                title_method=settings.title_method,
                target_level=settings.target_level,
                chunk_token_size=settings.chunk_token_size,
            )
        if not chunks:
            raise ValueError("Markdown 分块结果不能为空")
        await lease.progress(db, "embedding")
        contents = [chunk.text.strip() for chunk in chunks]
        vectors = await embedding.embed_texts(contents)
        if not embedding.dimension:
            raise ValueError("Embedding 模型未返回向量维度")
        generation = uuid4().hex
        records = [
            KnowledgeRecord(
                id=f"{generation}:{i}",
                content=content,
                vector=vector,
                metadata={
                    **chunk.metadata,
                    "uid": uid,
                    "kb_id": kb_id,
                    "file_id": file_id,
                    "file_name": file.original_file_name,
                    "chunk_id": f"{file_id}:{i}",
                    "chunk_index": i,
                },
            )
            for i, (chunk, content, vector) in enumerate(zip(chunks, contents, vectors, strict=True))
        ]
        binding = await _index_binding(db, uid, kb_id, file_id, lease, spec, embedding.dimension, batch_size)
        provisional = _discard_generation(db, binding.collection_name, generation, token=lease.token)
        if (getattr(file, "processing_params", None) or {}).get("_chunks"):
            await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.file_id == file_id))
        file.processing_params = {**file_params, **params, "_chunks": generation, "_token_count": await asyncio.to_thread(lambda: sum(map(count_tokens, contents)))}
        for i, record in enumerate(records):
            db.add(KnowledgeChunk(kb_id=kb_id, file_id=file_id, chunk_id=record.metadata["chunk_id"], chunk_index=i, generation=generation, content=record.content, location=record.metadata))
        await lease.progress(db, "indexing")
        for attempt in range(3):
            try:
                await _get_knowledge("milvus").build_file_index(collection_name=binding.collection_name, file_id=file_id, dimension=binding.embedding_dimension, records=records)
                break
            except Exception:
                if attempt == 2:
                    raise
                await asyncio.sleep(1)
                await lease.progress(db, "indexing")
        task, file = await _lock_for_publication(db, lease, uid, kb_id, file_id, "index", provisional)
        file.index_generation, file.status = generation, "indexed"
        await db.delete(provisional)
        _complete_file(task, file, chunk_count=len(records))
        await db.commit()
        return {
            "kb_id": kb_id,
            "file_id": file_id,
            "status": "indexed",
            "chunk_count": len(records),
            "collection_name": binding.collection_name,
            "embedding_model_spec": spec,
            "embedding_dimension": embedding.dimension,
        }
    except LeaseLost:
        raise
    except Exception as exc:
        await _fail_file(db, lease, uid, kb_id, file_id, "index", "parsed", exc)
        raise


async def _published_hits(db, uid, kb_id, store, collection_name, vector, limit, *, file_ids=None, **params):
    # 未发布或刚被删除的向量可能仍占用候选位置，按需扩大召回，始终先过滤再重排。
    count = limit
    while True:
        raw = await store.search(collection_name=collection_name, vector=vector, limit=count, **params)
        ids = {hit["entity"]["file_id"] for hit in raw}
        published = await KnowledgeFileRepository(db).published(uid, kb_id, ids)
        # 新分块正文与定位以 PostgreSQL 为准。旧文件没有分块行，继续使用已发布的旧集合。
        stored_ids = [h["entity"]["chunk_id"] for h in raw if getattr(published.get(h["entity"]["file_id"]), "chunk_generation", None)]
        chunks = {}
        if stored_ids:
            query = select(KnowledgeChunk).where(KnowledgeChunk.kb_id == kb_id, KnowledgeChunk.chunk_id.in_(stored_ids))
            chunks = {row.chunk_id: row for row in await db.scalars(query)}
        hits = []
        for hit in raw:
            entity = hit["entity"]
            if file_ids is not None and entity["file_id"] not in file_ids:
                continue
            file = published.get(entity["file_id"])
            if not file or str(hit["id"]) != f"{file.index_generation or file.file_id}:{entity['chunk_index']}":
                continue
            if getattr(file, "chunk_generation", None):
                chunk = chunks.get(entity["chunk_id"])
                if not chunk or (chunk.file_id, chunk.generation, chunk.chunk_index) != (file.file_id, file.index_generation, entity["chunk_index"]):
                    continue
                entity = {**entity, "chunk": chunk.content, "metadata": chunk.location}
            metadata = {**(entity.get("metadata") or {}), "file_name": file.original_file_name}
            hits.append({**hit, "id": entity["chunk_id"], "source": source_for(file, metadata), "entity": {**entity, "metadata": metadata}})
            if len(hits) == limit:
                return hits
        if len(raw) < count or count >= 4096:
            return hits
        count = min(count * 2, 4096)


async def search(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    query: str,
    limit: int | None = None,
    knowledge_type: str = "milvus",
    min_score: float | None = None,
    options: KnowledgeSearchOptions | None = None,
) -> dict[str, Any]:
    """临时选项只对本次检索生效。知识库配置和文件归属均由服务端读取。"""
    settings = await _workspace_settings(db, uid, kb_id)
    limit = settings.top_k if limit is None else limit
    if limit <= 0:
        raise ValueError("知识库检索 limit 必须大于 0")

    if not query.strip():
        raise ValueError("查询不能为空")
    overrides = options.model_dump(exclude_unset=True, exclude={"file_ids"}) if options else {}
    settings = settings.model_copy(update=overrides)
    validate_retrieval(settings)
    file_ids = options.file_ids if options else None
    if file_ids is not None:
        await KnowledgeWorkspaceRepository(db).files(kb_id, file_ids)
    if settings.kb_type != "milvus":
        from backend.services.knowledge_service.connectors import query as external_query

        if file_ids is not None:
            raise ValueError("外部知识库不支持按本地文件过滤")
        base = await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id)
        results = await external_query(base, query, {"final_top_k": limit, **overrides})
        hits = []
        for i, item in enumerate(results):
            info = item.get("metadata", {})
            key = info.get("chunk_id") or info.get("file_id") or str(i)
            hits.append(
                {"id": key, "distance": item.get("score"), "score_type": "external", "entity": {"chunk_id": key, "chunk_index": info.get("chunk_index", i), "chunk": item["content"], "file_id": info.get("file_id") or key, "metadata": info}}
            )
        return {"kb_id": kb_id, "hits": hits, "embedding_model_spec": "", "embedding_dimension": 0}
    if filename := settings.file_name.strip():
        ids = await db.scalars(select(KnowledgeFile.file_id).where(KnowledgeFile.kb_id == kb_id, KnowledgeFile.original_file_name.icontains(filename, autoescape=True)))
        file_ids = [i for i in ids if file_ids is None or i in file_ids]
    binding = await _require_binding(db, uid, kb_id)
    if file_ids == []:
        return _binding_result(binding, hits=[])
    store = _get_knowledge(knowledge_type)
    mode = settings.search_mode
    needs_match = any(value.strip() for value in (settings.required_terms, settings.excluded_terms, settings.exact_phrase))
    if mode != "vector" or needs_match:
        capabilities = await store.capabilities(binding.collection_name)
        if mode != "vector" and not capabilities["bm25"]:
            raise ValueError("当前集合缺少 BM25 索引，请使用向量检索或迁移集合")
        if needs_match and not capabilities["text_match"]:
            raise ValueError("当前集合未启用文本匹配，无法执行必含词、排除词或完整短语过滤")
    vector = None
    if mode != "keyword":
        embedding, _, _ = await _create_embedding_service(
            db,
            binding.embedding_model_spec,
            expected_dimension=binding.embedding_dimension,
            batch_size=binding.embedding_batch_size,
        )
        vector = await embedding.embed_query(query)
    rerank_model_spec = (settings.reranker_model or sys_config.rerank_model).strip() if settings.rerank else ""
    candidate_limit = max(limit, settings.candidate_limit) if rerank_model_spec or settings.enable_graph else limit
    if mode == "keyword":
        candidate_limit = settings.bm25_top_k
    hits = await _published_hits(
        db,
        uid,
        kb_id,
        store,
        binding.collection_name,
        vector,
        candidate_limit,
        file_ids=file_ids,
        mode=mode,
        query=query,
        expression=text_filter(settings, file_ids),
        weights=(settings.vector_weight, settings.bm25_weight),
        **({"bm25_top_k": settings.bm25_top_k, "drop_ratio": settings.bm25_drop_ratio_search} if mode != "vector" else {}),
    )
    threshold = settings.min_score if min_score is None else min_score
    hits = apply_score_policy(hits, mode, threshold)
    if settings.enable_graph and settings.graph_weight:
        from backend.services.knowledge_service.graph.build import fuse

        hits = await fuse(db, binding, store, query, vector, hits, settings, file_ids)
    for hit in hits:
        hit["highlights"] = highlights(hit["entity"].get("chunk", ""), query, settings)
    if not rerank_model_spec:
        return _binding_result(binding, hits=hits[:limit])
    if not hits:
        return _binding_result(
            binding,
            hits=[],
            rerank={
                "applied": False,
                "model_spec": rerank_model_spec,
                "candidate_count": 0,
                "result_count": 0,
            },
        )

    try:
        reranked_hits = await _rerank_hits(
            db=db,
            query=query,
            hits=hits,
            limit=limit,
            model_spec=settings.reranker_model,
        )
    except Exception:
        logger.exception(
            "知识库 Rerank 失败：uid=%s kb_id=%s model=%s candidate_count=%s",
            uid,
            kb_id,
            rerank_model_spec,
            len(hits),
        )
        raise

    return _binding_result(
        binding,
        hits=reranked_hits,
        rerank={
            "applied": True,
            "model_spec": rerank_model_spec,
            "candidate_count": len(hits),
            "result_count": len(reranked_hits),
        },
    )


async def delete_records(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    record_ids: Sequence[str],
    knowledge_type: str = "milvus",
) -> dict[str, Any]:
    """删除用户知识库中的指定向量记录。"""
    if not record_ids:
        raise ValueError("待删除记录 ID 不能为空")

    binding = await _require_binding(db, uid, kb_id)
    keys = [item.rpartition(":") for item in record_ids]
    files = await KnowledgeFileRepository(db).published(uid, kb_id, {key[0] for key in keys})
    if any(file_id not in files or not index.isdecimal() for file_id, _, index in keys):
        raise ValueError("分块不属于当前库的已发布文件")
    result = await _get_knowledge(knowledge_type).delete(
        collection_name=binding.collection_name,
        record_ids=[f"{files[file_id].index_generation or file_id}:{index}" for file_id, _, index in keys],
    )
    return _binding_result(binding, result=result)


async def status(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    knowledge_type: str = "milvus",
) -> dict[str, Any]:
    """读取绑定知识库对应 Milvus 集合的状态。"""
    binding = await _require_binding(db, uid, kb_id)
    result = await _get_knowledge(knowledge_type).status(
        collection_name=binding.collection_name
    )
    return _binding_result(binding, status=result)


async def list_knowledge_bases(
    db: AsyncSession,
    *,
    uid: str,
) -> list[KnowledgeBase]:
    """列出当前用户的全部知识库。"""
    return await KnowledgeBaseRepository(db).list_for_user(uid=uid)


async def get_knowledge_base(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
) -> KnowledgeBase:
    """读取属于当前用户的指定知识库。"""
    knowledge_base = await KnowledgeBaseRepository(db).get_for_user(
        uid=uid,
        kb_id=kb_id,
    )
    if knowledge_base is None:
        raise LookupError(f"知识库不存在：{kb_id}")
    return knowledge_base


def _cleanup_unbound_original(db, file):
    name = getattr(file, "original_object_name", None)
    if isinstance(name, str) and name.startswith("knowledge-staged/"):
        enqueue_cleanup(db, "object", name=name)


async def delete_knowledge_base(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
) -> dict[str, Any]:
    """删除知识库及其文件、向量与图谱数据。"""
    repo = KnowledgeWorkspaceRepository(db)
    knowledge_base = await repo.require_base(uid, kb_id, lock=True)
    # ORM 级联先删文件再删库。先按 worker 的顺序锁定活动任务，避免任务行和文件行反序。
    await repo.lock_tasks_for_deletion(kb_id)
    files = await KnowledgeFileRepository(db).list_for_user(uid=uid, kb_id=kb_id)
    binding = await KnowledgeEmbeddingBindingRepository(db).get(uid=uid, kb_id=kb_id)
    if binding:
        for name in (binding.collection_name, _entity_collection_name(uid, kb_id)):
            enqueue_cleanup(db, "collection", collection_name=name)
        if (isinstance(knowledge_base.settings, dict) and knowledge_base.settings.get("_triple_index")) or any((getattr(f, "processing_params", None) or {}).get("_chunks") for f in files):
            enqueue_cleanup(db, "collection", collection_name=_entity_collection_name(uid, kb_id) + "_triple")
    enqueue_cleanup(db, "graph", kb_id=kb_id)
    enqueue_cleanup(db, "prefix", prefix=f"knowledge-files/{uid}/{kb_id}/")
    for file in files:
        _cleanup_unbound_original(db, file)
    await db.delete(knowledge_base)
    await db.commit()
    return {"kb_id": kb_id, "deleted_file_count": len(files)}


async def list_files(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
) -> list[KnowledgeFile]:
    """列出当前用户指定知识库中的全部文件。"""
    knowledge_base = await KnowledgeBaseRepository(db).get_for_user(
        uid=uid,
        kb_id=kb_id,
    )
    if knowledge_base is None:
        raise LookupError(f"知识库不存在：{kb_id}")

    return await KnowledgeFileRepository(db).list_for_user(
        uid=uid,
        kb_id=kb_id,
    )


async def delete_file(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    file_id: str,
    lease: TaskLease | None = None,
) -> dict[str, Any]:
    """文件删除和三个外部存储的回收意图一次提交。"""
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id, lock=True)
    if lease:
        task, file = await lease.file(db, uid, kb_id, file_id, "delete", start=True)
        _complete_file(task, file)
    else:
        file = (await repo.files(kb_id, [file_id], lock=True))[0]
    binding = await KnowledgeEmbeddingBindingRepository(db).get(uid=uid, kb_id=kb_id)
    await _stage_file_deletion(db, uid, kb_id, file, binding)
    await db.commit()
    return {"file_id": file_id}


async def _stage_file_deletion(db, uid, kb_id, file, binding):
    file_id = file.file_id
    if binding:
        for name in (binding.collection_name, _entity_collection_name(uid, kb_id)):
            enqueue_cleanup(db, "vectors", collection_name=name, filter=f'file_id == "{file_id}"')
        if file.processing_params.get("_chunks"):
            enqueue_cleanup(db, "vectors", collection_name=_entity_collection_name(uid, kb_id) + "_triple", filter=f'file_id == "{file_id}"')
    enqueue_cleanup(db, "graph", kb_id=kb_id, file_id=file_id)
    enqueue_cleanup(db, "prefix", prefix=f"knowledge-files/{uid}/{kb_id}/{file_id}/")
    _cleanup_unbound_original(db, file)
    await db.delete(file)


async def delete_node(db, base, doc_id):
    """调用者持库锁。整棵子树的文件和回收记录一起提交，防止 ON DELETE SET NULL 将文件移到根目录。"""
    from backend.infrastructure.database.models import KnowledgeFolder

    repo = KnowledgeWorkspaceRepository(db)
    kb_id, uid = base.kb_id, base.uid
    folder = await db.scalar(select(KnowledgeFolder).where(KnowledgeFolder.kb_id == kb_id, KnowledgeFolder.folder_id == doc_id))
    if not folder:
        return await delete_file(db, uid=uid, kb_id=kb_id, file_id=doc_id)
    tree = await repo.folders(kb_id)
    descendants = {doc_id}
    while children := {f.folder_id for f in tree if f.parent_id in descendants} - descendants:
        descendants.update(children)
    query = select(KnowledgeFile).where(KnowledgeFile.kb_id == kb_id, KnowledgeFile.folder_id.in_(descendants)).order_by(KnowledgeFile.file_id)
    files = list(await db.scalars(query.with_for_update()))
    binding = await KnowledgeEmbeddingBindingRepository(db).get(uid=uid, kb_id=kb_id)
    for file in files:
        await _stage_file_deletion(db, uid, kb_id, file, binding)
    await db.flush()
    await db.delete(folder)
    await db.commit()
    return {"folder_id": doc_id, "deleted_file_count": len(files)}


async def download_file(db, *, uid: str, kb_id: str, file_id: str):
    file = await KnowledgeFileRepository(db).get_for_user(uid=uid, kb_id=kb_id, file_id=file_id)
    if file is None:
        raise LookupError("文件不存在")
    content = await get_storage().adownload_file(_KNOWLEDGE_BUCKET, file.original_object_name)
    return file.original_file_name, file.content_type, content


async def get_file_markdown(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    file_id: str,
) -> dict[str, Any]:
    """读取知识文件已解析的 Markdown 产物。"""
    file_record = await KnowledgeFileRepository(db).get_for_user(
        uid=uid,
        kb_id=kb_id,
        file_id=file_id,
    )
    if file_record is None:
        raise LookupError(f"知识文件不存在：{file_id}")
    if not file_record.markdown_object_name:
        raise LookupError("解析结果不存在")

    markdown = await get_storage().adownload_file(
        _KNOWLEDGE_BUCKET,
        file_record.markdown_object_name,
    )
    return {
        "file_id": file_id,
        "revision": file_record.markdown_revision,
        "file_name": file_record.original_file_name,
        "generation": (file_record.index_generation or file_id) if file_record.status in {"indexed", "extracting", "extracted"} else None,
        "markdown": markdown.decode(errors="ignore"),
    }


async def _require_chat_model_ref(
    db: AsyncSession,
    model_ref: str | None = None,
) -> str:
    """校验显式传入的聊天模型，或从已启用目录中选择首个可用聊天模型。"""
    if isinstance(model_ref, str) and model_ref.strip():
        resolved = await get_enabled_model(db, model_ref.strip(), category="chat")
        return resolved.model_ref
    catalog = await list_models(db, category="chat")
    for entry in catalog.values():
        models = entry.get("models") or []
        if models:
            return f"{entry['provider_id']}:{models[0]['model_id']}"
    raise ValueError("未配置可用的聊天模型")


async def _published_chunks(store: MilvusKnowledge, collection_name: str, file: KnowledgeFile):
    """按原文顺序分页读取旧索引，同时保留分块的定位信息。"""
    offset = 0
    page_size = 64
    while True:
        rows = await store.list_chunks(
            collection_name=collection_name, file_id=file.file_id, generation=file.index_generation or file.file_id,
            limit=page_size, offset=offset,
        )
        if not rows and offset == 0:
            raise ValueError("没有找到已发布的分块，请检查索引")
        for row in rows:
            if row["chunk_index"] != offset:
                raise ValueError("已发布分块序号不连续，请检查索引")
            yield row["chunk"], {**source_for(file, row.get("metadata") or {}), "chunk_index": offset}
            offset += 1
        if len(rows) < page_size:
            return


@dataclass
class _ExtractedGraph:
    """按文件合并抽取结果，实体和有向关系各保留第一份证据。"""

    entities: dict[str, tuple[GraphEntity, dict]] = field(default_factory=dict)
    relations: dict[tuple[str, str, str], dict] = field(default_factory=dict)

    def add(self, result: GraphExtractionResult, source: dict) -> None:
        names = set()
        for entity in result.entities:
            name = entity.name.strip().casefold()
            if name:
                names.add(name)
                self.entities.setdefault(name, (entity, source))
        for relation in result.relations:
            start, end = relation.source.strip().casefold(), relation.target.strip().casefold()
            if start in names and end in names and start != end:
                self.relations.setdefault((start, end, relation.type), source)


async def extract_file(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    file_id: str,
    lease: TaskLease,
    model_ref: str | None = None,
) -> dict[str, Any]:
    """抽取知识文件实体关系并写入 Neo4j 与 Milvus 实体集合。"""
    task, file_record = await lease.file(db, uid, kb_id, file_id, "extract", start=True)
    if file_record.status not in {"indexed", "extracted"}:
        raise ValueError(f"知识文件当前状态不允许抽取：{file_record.status}")
    if not file_record.markdown_object_name:
        raise ValueError("知识文件缺少已解析的 Markdown")
    payload = getattr(task, "payload", {}) or {}
    expected = payload.get("generations", {})
    if file_id in expected and expected[file_id] != file_record.index_generation:
        raise KnowledgeConflict("文档代次已变化，请重新登记图谱任务")
    re_extract = file_record.status == "extracted"

    file_record.status, file_record.error_message = "extracting", None
    await db.commit()
    try:
        if payload.get("mode") == "clear":
            from backend.services.knowledge_service.graph.build import clear_file

            return await clear_file(db, lease, uid, kb_id, file_id)
        if (getattr(file_record, "processing_params", None) or {}).get("_chunks"):
            from backend.services.knowledge_service.graph.build import project

            return await project(db, lease, uid, kb_id, file_record, task)
        entity_store = _get_knowledge("milvus")
        graph_store = get_graph_store()
        binding = await _require_binding(db, uid, kb_id)
        chat_model_ref = await _require_chat_model_ref(db, model_ref)
        provider_id, model_id = chat_model_ref.split(":", 1)
        extractor = GraphExtractor(model=await load_chat_model(provider_id=provider_id, model_id=model_id, db=db))
        graph = _ExtractedGraph()
        async for text, source in _published_chunks(entity_store, binding.collection_name, file_record):
            graph.add(await extractor.extract(text), source)

        vectors = []
        if graph.entities:
            embedding, _, _ = await _create_embedding_service(
                db,
                binding.embedding_model_spec,
                expected_dimension=binding.embedding_dimension,
                batch_size=binding.embedding_batch_size,
            )
            vectors = await embedding.embed_texts([entity.name for entity, _ in graph.entities.values()])

        return await _publish_extracted_graph(
            db, lease=lease, binding=binding, file_id=file_id, re_extract=re_extract,
            graph=graph, vectors=vectors, entity_store=entity_store, graph_store=graph_store,
        )
    except LeaseLost:
        raise
    except Exception as exc:
        await _fail_file(db, lease, uid, kb_id, file_id, "extract", "indexed", exc)
        raise


async def _publish_extracted_graph(
    db: AsyncSession,
    *,
    lease: TaskLease,
    binding: KnowledgeEmbeddingBinding,
    file_id: str,
    re_extract: bool,
    graph: _ExtractedGraph,
    vectors: list[list[float]],
    entity_store: MilvusKnowledge,
    graph_store: Neo4jGraphStore,
) -> dict[str, Any]:
    """将旧索引的实体和关系写入存储，再随文件状态提交任务结果。"""
    uid, kb_id = binding.uid, binding.kb_id
    entity_collection = _entity_collection_name(uid, kb_id)
    # 图谱为原地更新。只在外部投影阶段串行同库写入，模型推理期间不持有库锁。
    await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id, lock=True)
    task, file_record = await lease.file(db, uid, kb_id, file_id, "extract")
    name_to_id: dict[str, str] = {}
    new_entities: list[dict[str, Any]] = []
    entity_rows: list[dict[str, Any]] = []
    if re_extract:
        await entity_store.delete(collection_name=entity_collection, filter=f'file_id == "{file_id}"')
        await graph_store.delete_by_file(kb_id=kb_id, file_id=file_id)
    for name_key, vector in zip(graph.entities, vectors, strict=True):
        entity, source = graph.entities[name_key]
        hits = await entity_store.search_entities(
            collection_name=entity_collection,
            vector=vector,
            limit=1,
        )
        if hits and hits[0]["distance"] >= _ENTITY_DEDUPE_THRESHOLD:
            # 旧向量的删除可能还在重试，不要把新关系挂到已失效的实体。
            candidate_file_id = hits[0]["entity"]["file_id"]
            if await KnowledgeFileRepository(db).published(uid, kb_id, [candidate_file_id], graph=True):
                name_to_id[name_key] = hits[0]["id"]
                continue
        entity_id = uuid4().hex
        name_to_id[name_key] = entity_id
        new_entities.append(
            {
                "entity_id": entity_id,
                "source": source,
                "name": entity.name,
                "type": entity.type,
                "description": entity.description,
            }
        )
        entity_rows.append(
            {
                "id": entity_id,
                "name": entity.name,
                "entity_type": entity.type,
                "description": entity.description,
                "file_id": file_id,
                "entity_embeding": vector,
            }
        )
    if new_entities:
        await graph_store.upsert_entities(
            kb_id=kb_id,
            file_id=file_id,
            entities=new_entities,
        )
        await entity_store.upsert_entities(
            collection_name=entity_collection,
            dimension=binding.embedding_dimension,
            rows=entity_rows,
        )

    relations: list[dict[str, Any]] = []
    seen_relations: set[tuple[str, str, str]] = set()
    for (source_name, target_name, relation_type), source in graph.relations.items():
        source_id = name_to_id.get(source_name)
        target_id = name_to_id.get(target_name)
        if not source_id or not target_id or source_id == target_id:
            continue
        signature = (source_id, target_id, relation_type)
        if signature in seen_relations:
            continue
        seen_relations.add(signature)
        relations.append(
            {
                "relation_id": uuid4().hex,
                "source_entity_id": source_id,
                "target_entity_id": target_id,
                "type": relation_type,
                "source": source,
            }
        )
    if relations:
        await graph_store.create_relations(
            kb_id=kb_id,
            file_id=file_id,
            relations=relations,
        )

    task, file_record = await lease.file(db, uid, kb_id, file_id, "extract")
    file_record.status = "extracted"
    counts = {"entity_count": len(graph.entities), "relation_count": len(relations)}
    _complete_file(task, file_record, **counts)
    await db.commit()
    return {"kb_id": kb_id, "file_id": file_id, "status": "extracted", **counts}


async def get_graph(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
) -> dict[str, Any]:
    """读取知识库全量实体与关系图谱。"""
    knowledge_base = await KnowledgeBaseRepository(db).get_for_user(
        uid=uid,
        kb_id=kb_id,
    )
    if knowledge_base is None:
        raise LookupError(f"知识库不存在：{kb_id}")

    graph = await get_graph_store().get_graph(kb_id=kb_id)
    ids = {node["file_id"] for node in graph["nodes"]} | {edge.get("file_id") for edge in graph["edges"]}
    visible = await KnowledgeFileRepository(db).published(uid, kb_id, ids - {None}, graph=True)

    def current(record):
        file_id = record.get("file_id")
        file = visible.get(file_id)
        if file is None:
            return False
        source = record.get("source")
        if source is None:  # 旧图谱只有文件级来源。
            return True
        return source["revision"] == file.markdown_revision and source["generation"] == (
            file.index_generation or file_id
        )

    nodes = [node for node in graph["nodes"] if current(node)]
    entity_ids = {node["entity_id"] for node in nodes}
    edges = [
        edge
        for edge in graph["edges"]
        if edge["source_entity_id"] in entity_ids
        and edge["target_entity_id"] in entity_ids
        and current(edge)
    ]
    return {
        "kb_id": kb_id,
        "nodes": nodes,
        "edges": edges,
        "entity_count": len(nodes),
        "relation_count": len(edges),
    }


async def search_entities(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    query: str,
    limit: int,
) -> dict[str, Any]:
    """使用实体向量检索知识库实体。"""
    binding = await _require_binding(db, uid, kb_id)
    embedding, _, _ = await _create_embedding_service(
        db,
        binding.embedding_model_spec,
        expected_dimension=binding.embedding_dimension,
        batch_size=binding.embedding_batch_size,
    )
    vector = await embedding.embed_query(query)
    hits = await _get_knowledge("milvus").search_entities(
        collection_name=_entity_collection_name(uid, kb_id),
        vector=vector,
        limit=limit,
    )
    visible = await KnowledgeFileRepository(db).published(
        uid, kb_id, {hit["entity"]["file_id"] for hit in hits}, graph=True
    )
    return {
        "kb_id": kb_id,
        "hits": [
            {
                "entity_id": hit["id"],
                "name": hit["entity"]["name"],
                "type": hit["entity"]["entity_type"],
                "description": hit["entity"]["description"],
                "file_id": hit["entity"]["file_id"],
                "similarity": hit["distance"],
            }
            for hit in hits
            if hit["entity"]["file_id"] in visible
        ],
    }


async def chat(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    query: str,
    limit: int | None,
    model_ref: str | None = None,
) -> dict[str, Any]:
    """基于知识库检索结果同步生成带引用的回答。"""
    result = await search(
        db,
        uid=uid,
        kb_id=kb_id,
        query=query,
        limit=limit,
    )
    hits = result["hits"]
    citations: list[dict[str, Any]] = []
    for hit in hits:
        entity = hit["entity"]
        metadata = dict(entity.get("metadata") or {})
        citations.append(
            {
                "file_id": entity["file_id"],
                "file_name": metadata.get("file_name") or entity["file_id"],
                "chunk_id": entity["chunk_id"],
                "excerpt": entity["chunk"][:_CITATION_EXCERPT_CHARS],
                "source": hit.get("source"),
            }
        )
    if not citations:
        return {
            "kb_id": kb_id,
            "answer": _CHAT_NO_ANSWER,
            "citations": [],
        }

    segments = "\n\n".join(
        f"[{index}]（来源文件：{citation['file_name']}）\n"
        f"{hits[position]['entity']['chunk']}"
        for position, (citation, index) in enumerate(
            zip(citations, range(1, len(citations) + 1), strict=True)
        )
    )
    chat_model_ref = await _require_chat_model_ref(db, model_ref)
    provider_id, model_id = chat_model_ref.split(":", 1)
    model = await load_chat_model(provider_id=provider_id, model_id=model_id, db=db)
    response = await model.ainvoke(
        [
            SystemMessage(content=_CHAT_SYSTEM_PROMPT),
            HumanMessage(content=f"{segments}\n\n用户问题：{query}"),
        ]
    )
    return {
        "kb_id": kb_id,
        "answer": response.content,
        "citations": citations,
    }


def _get_knowledge(knowledge_type: str) -> MilvusKnowledge:
    """读取指定类型的向量存储。"""
    knowledge = KnowledgeFactory.create(knowledge_type)
    if not isinstance(knowledge, MilvusKnowledge):
        raise ValueError(f"暂不支持知识库类型：{knowledge_type}")
    return knowledge


async def _rerank_hits(
    *,
    db: AsyncSession,
    query: str,
    hits: Sequence[Mapping[str, Any]],
    limit: int,
    model_spec: str | None = None,
) -> list[dict[str, Any]]:
    """重排 Milvus 命中并保留原始业务字段和向量分数。"""
    documents, hits_by_id = _prepare_rerank_documents(hits)
    reranker = await load_reranker(model_spec, db=db) if model_spec else await load_reranker(db=db)
    results = await reranker.arerank(
        query,
        documents,
        top_n=limit,
    )

    reranked_hits: list[dict[str, Any]] = []
    for result in results:
        hit = dict(hits_by_id[result.document.id])
        hit["retrieval_rank"] = result.document.original_rank
        hit["rerank_score"] = result.relevance_score
        hit["rerank_rank"] = result.rerank_rank
        reranked_hits.append(hit)
    return reranked_hits


def _prepare_rerank_documents(
    hits: Sequence[Mapping[str, Any]],
) -> tuple[list[RerankDocument], dict[str, dict[str, Any]]]:
    """将 Milvus 命中转换为通用 Rerank 候选。"""
    documents: list[RerankDocument] = []
    hits_by_id: dict[str, dict[str, Any]] = {}

    for original_rank, raw_hit in enumerate(hits, start=1):
        hit = dict(raw_hit)
        raw_entity = hit.get("entity")
        entity = raw_entity if isinstance(raw_entity, Mapping) else hit

        document_id = str(
            entity.get("chunk_id") or hit.get("id") or ""
        ).strip()
        if not document_id:
            raise ValueError("Milvus 命中缺少 chunk_id")
        if document_id in hits_by_id:
            raise ValueError(f"Milvus 命中 chunk_id 重复：{document_id}")

        text = entity.get("chunk")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"Milvus 命中缺少分块正文：{document_id}")

        raw_metadata = entity.get("metadata")
        metadata = (
            dict(raw_metadata) if isinstance(raw_metadata, Mapping) else {}
        )
        for key in ("file_id", "chunk_index"):
            value = entity.get(key)
            if value is not None:
                metadata.setdefault(key, value)

        documents.append(
            RerankDocument(
                id=document_id,
                text=text,
                original_rank=original_rank,
                retrieval_score=hit.get("distance"),
                metadata=metadata,
            )
        )
        hits_by_id[document_id] = hit

    return documents, hits_by_id


async def _require_binding(
    db: AsyncSession,
    uid: str,
    kb_id: str,
) -> KnowledgeEmbeddingBinding:
    """读取绑定，不允许查询路径隐式创建模型契约。"""
    binding = await KnowledgeEmbeddingBindingRepository(db).get(
        uid=uid,
        kb_id=kb_id,
    )
    if binding is None:
        raise LookupError(f"知识库尚未建立 Embedding 绑定：{kb_id}")
    return binding


async def _create_embedding_service(
    db: AsyncSession,
    model_spec: str | None,
    *,
    expected_dimension: int | None,
    batch_size: int | None,
) -> tuple[EmbeddingService, str, int]:
    """根据入库模型配置装配无基础设施依赖的向量服务。"""
    resolved_spec = (model_spec or sys_config.embed_model).strip()
    if not resolved_spec:
        raise ValueError("未配置 Embedding 模型，应设置 EMBED_MODEL=provider_id:model_id")
    resolved_batch_size = batch_size or sys_config.embedding_batch_size
    embedding_model = await load_embedding_model(resolved_spec, db=db)
    service = EmbeddingService(
        embedding_model,
        model_spec=resolved_spec,
        batch_size=resolved_batch_size,
        expected_dimension=expected_dimension,
    )
    return service, resolved_spec, resolved_batch_size


def _collection_name(uid: str, kb_id: str) -> str:
    """生成用户隔离且满足 Milvus 命名约束的集合名。"""
    digest = sha256(f"{uid}:{kb_id}".encode()).hexdigest()[:32]
    return f"kb_{digest}"


def _entity_collection_name(uid: str, kb_id: str) -> str:
    """生成实体向量集合名，与分块集合共用同一摘要。"""
    digest = sha256(f"{uid}:{kb_id}".encode()).hexdigest()[:32]
    return f"{_ENTITY_COLLECTION_PREFIX}{digest}"


def _binding_result(
    binding: KnowledgeEmbeddingBinding,
    **payload: Any,
) -> dict[str, Any]:
    """附带调用方可核对的持久模型契约。"""
    return {
        "kb_id": binding.kb_id,
        "embedding_model_spec": binding.embedding_model_spec,
        "embedding_dimension": binding.embedding_dimension,
        "embedding_batch_size": binding.embedding_batch_size,
        **payload,
    }


async def list_file_chunks(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    file_id: str,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    """只读读取知识文件已入库的分块，按 chunk_index 排序。"""
    if limit <= 0:
        raise ValueError("分块读取 limit 必须大于 0")
    if offset < 0:
        raise ValueError("分块读取 offset 不能为负数")

    knowledge_base = await KnowledgeBaseRepository(db).get_for_user(
        uid=uid,
        kb_id=kb_id,
    )
    if knowledge_base is None:
        raise LookupError(f"知识库不存在：{kb_id}")
    file_record = await KnowledgeFileRepository(db).get_for_user(
        uid=uid,
        kb_id=kb_id,
        file_id=file_id,
    )
    if file_record is None:
        raise LookupError(f"知识文件不存在：{file_id}")

    binding = await KnowledgeEmbeddingBindingRepository(db).get(
        uid=uid,
        kb_id=kb_id,
    )
    if binding is None or file_record.status not in {"indexed", "extracting", "extracted"}:
        return {"file_id": file_id, "chunks": [], "has_more": False}

    if (getattr(file_record, "processing_params", None) or {}).get("_chunks"):
        rows = [
            {"chunk_id": row.chunk_id, "chunk_index": row.chunk_index, "chunk": row.content, "metadata": row.location, "extraction_result": row.extraction}
            for row in await db.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.kb_id == kb_id, KnowledgeChunk.file_id == file_id, KnowledgeChunk.generation == file_record.index_generation).order_by(KnowledgeChunk.chunk_index).limit(limit + 1).offset(offset)
            )
        ]
    else:
        rows = await _get_knowledge("milvus").list_chunks(
            collection_name=binding.collection_name,
            file_id=file_id,
            generation=file_record.index_generation or file_id,
            limit=limit + 1,
            offset=offset,
        )
    has_more = len(rows) > limit
    chunks = [
        {
            "chunk_id": str(row.get("chunk_id") or row.get("id") or ""),
            "chunk_index": int(row.get("chunk_index") or 0),
            "content": str(row.get("chunk") or ""),
            "metadata": {**(row.get("metadata") or {}), "file_name": file_record.original_file_name},
            "source": source_for(file_record, row.get("metadata") or {}),
            "extraction_result": row.get("extraction_result"),
        }
        for row in rows[:limit]
    ]
    return {"file_id": file_id, "chunks": chunks, "has_more": has_more}


async def _workspace_settings(db, uid: str, kb_id: str) -> KnowledgeSettings:
    base = await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id)
    return KnowledgeSettings.model_validate(base.settings)


async def agent_search(db, *, uid, thread_id, run_id, query, kb_id=None, limit=None):
    """工具入参只选择业务库。模型、向量集合和当前权限都从后端读取。"""
    if not query.strip() or len(query) > 2000 or (limit is not None and not 1 <= limit <= 50):
        raise ValueError("请输入有效查询，返回条数应在 1 到 50 之间")
    bases = await KnowledgeBaseRepository(db).selected_for_run(uid=uid, thread_id=thread_id, run_id=run_id)
    if not bases or (kb_id is not None and kb_id not in bases):
        raise LookupError("当前会话未选择该知识库或已无权访问")
    if kb_id is None:
        if len(bases) > 1:
            return {"available_bases": bases, "message": "请从当前会话已选择的知识库中指定 kb_id"}
        kb_id = next(iter(bases))
    return await search_chunks(db, uid=uid, kb_id=kb_id, query=query.strip(), limit=limit)


def _validate_agent_page(offset, limit):
    if type(offset) is not int or not 0 <= offset <= 10000 or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("偏移量应在 0 到 10000 之间，返回条数应在 1 到 20 之间")


async def agent_search_files(db, *, uid, thread_id, run_id, kb_id, query, offset, limit):
    """按字面文件名查找可阅读的已发布原文。"""
    _validate_agent_page(offset, limit)
    if len(query) > 128 or "\0" in query:
        raise ValueError("请提供最多 128 个字符的文件名片段")
    selected = await KnowledgeBaseRepository(db).selected_for_run(uid=uid, thread_id=thread_id, run_id=run_id)
    if kb_id not in selected:
        raise LookupError("当前会话未选择该知识库或已无权访问")
    rows = await KnowledgeFileRepository(db).search_published_files(uid, kb_id, query.strip(), offset, limit + 1)
    return {
        "kb_id": kb_id,
        "files": [{"file_id": row.file_id, "file_name": row.original_file_name} for row in rows[:limit]],
        "has_more": len(rows) > limit,
    }


async def agent_list_bases(db, *, uid, thread_id, run_id, offset, limit):
    """只列出当前运行可见的库名和业务 ID，不返回配置、连接或用户信息。"""
    _validate_agent_page(offset, limit)
    bases = await KnowledgeBaseRepository(db).selected_for_run(uid=uid, thread_id=thread_id, run_id=run_id)
    items = sorted(bases.items())[offset:offset + limit]
    return {
        "knowledge_bases": [{"kb_id": key, "name": name} for key, name in items],
        "has_more": offset + limit < len(bases),
    }


async def agent_document(db, *, uid, thread_id, run_id, kb_id, file_id, start_line, limit, start_column=1, query=None):
    """下载前后都核验运行权限与发布修订，避免慢请求返回已被撤回的旧原文。"""
    if not (0 < len(kb_id) <= 128 and 0 < len(file_id) <= 64) or "\0" in kb_id + file_id:
        raise ValueError("请使用检索结果中的知识库和文件 ID")
    validate_window(start_line, start_column, limit, query)
    bases = KnowledgeBaseRepository(db)
    files = KnowledgeFileRepository(db)

    async def current():
        selected = await bases.selected_for_run(uid=uid, thread_id=thread_id, run_id=run_id)
        if kb_id not in selected:
            return None
        return await files.published_document(uid, kb_id, file_id)

    document = await current()
    if not document or not document.markdown_object_name:
        raise LookupError("当前会话不可读取该文档或文档尚未发布")
    try:
        raw = await get_storage().adownload_file(
            _KNOWLEDGE_BUCKET, document.markdown_object_name, max_bytes=MAX_MARKDOWN_BYTES,
        )
        markdown = raw.decode("utf-8")
    except Exception:
        # 存储错误可能包含内部对象名、连接地址或访问参数。
        raise LookupError("无法读取原文，请改用知识库检索。原文读取上限为 4 MiB") from None
    window = await asyncio.to_thread(
        document_window, markdown, start_line=start_line, start_column=start_column, limit=limit, query=query,
    )
    if document != await current():
        raise LookupError("文档或访问范围已变化，请重新检索")
    return {
        "kb_id": kb_id, "file_id": file_id, "file_name": document.original_file_name,
        "revision": document.markdown_revision, "generation": document.index_generation or file_id,
        **window,
    }


async def search_chunks(
    db: AsyncSession,
    *,
    uid: str,
    kb_id: str,
    query: str,
    limit: int | None = None,
    min_score: float | None = None,
    options: KnowledgeSearchOptions | None = None,
) -> dict[str, Any]:
    """检索知识库分块并归一化 Milvus 命中结构。"""
    result = await search(
        db,
        uid=uid,
        kb_id=kb_id,
        query=query,
        limit=limit,
        min_score=min_score,
        options=options,
    )
    return {
        "kb_id": kb_id,
        "hits": [_chunk_hit(hit) for hit in result.get("hits", [])],
        "rerank": result.get("rerank"),
        "embedding_model_spec": result["embedding_model_spec"],
        "embedding_dimension": result["embedding_dimension"],
    }


def _chunk_hit(raw_hit: Mapping[str, Any]) -> dict[str, Any]:
    """将 Milvus 原始命中转换为前端稳定的分块结构。"""
    hit = dict(raw_hit)
    raw_entity = hit.get("entity")
    entity = dict(raw_entity) if isinstance(raw_entity, Mapping) else {}
    raw_metadata = entity.get("metadata")
    metadata = dict(raw_metadata) if isinstance(raw_metadata, Mapping) else {}
    chunk_id = str(entity.get("chunk_id") or hit.get("id") or "")
    file_id = str(entity.get("file_id") or metadata.get("file_id") or "")
    file_name = str(metadata.get("file_name") or metadata.get("source") or file_id or "Unknown file")
    try:
        chunk_index = int(entity.get("chunk_index") or 0)
    except (TypeError, ValueError):
        chunk_index = 0
    score = hit.get("distance")
    rerank_score = hit.get("rerank_score")
    retrieval_rank = hit.get("retrieval_rank")
    rerank_rank = hit.get("rerank_rank")
    return {
        "chunk_id": chunk_id,
        "chunk_index": chunk_index,
        "file_id": file_id,
        "file_name": file_name,
        "content": str(entity.get("chunk") or ""),
        "source": hit.get("source"),
        **{k: hit[k] for k in ("graph_score", "fusion_sources", "fusion_score") if k in hit},
        "score_type": hit.get("score_type", "cosine"),
        "highlights": hit.get("highlights", []),
        "score": float(score) if isinstance(score, (int, float)) else None,
        "rerank_score": (float(rerank_score) if isinstance(rerank_score, (int, float)) else None),
        "retrieval_rank": (int(retrieval_rank) if isinstance(retrieval_rank, (int, float)) else None),
        "rerank_rank": (int(rerank_rank) if isinstance(rerank_rank, (int, float)) else None),
    }
