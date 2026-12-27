"""知识库配置与权限视图。仅白名单字段进入响应和检索配置。"""

from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from backend.infrastructure.database.models import KnowledgeBase, KnowledgeChunk, KnowledgeFile, KnowledgeFolder
from backend.services.knowledge_service import operations as service
from backend.services.knowledge_service.access import normalize_share_config, permission, principal, validate_departments
from backend.services.knowledge_service.connectors import CONNECTORS, seal
from backend.services.knowledge_service.query_options import retrieval_config_options
from backend.services.knowledge_service.repositories.knowledge_workspace_repository import translate_name_conflict
from backend.services.knowledge_service.retrieval import validate_retrieval
from backend.services.knowledge_service.schemas import EntryName, KnowledgeSearchOptions, KnowledgeSettings


class BaseInput(BaseModel):
    name: EntryName
    description: str = Field(default="", max_length=10000)
    additional_params: dict | None = None
    llm_model_spec: str | None = None
    share_config: dict | None = None


# 新建入口与存量库的连接器注册表分开，暂时关闭的来源仍可读取。
CreatableKnowledgeType = Literal["milvus", "feishu"]


class CreateBase(BaseInput):
    kb_type: CreatableKnowledgeType = "milvus"
    embedding_model_spec: str | None = None


def configure(payload, actor, kind, previous=None):
    settings = dict(previous or {})
    additional = payload.additional_params or {}
    if kind == "milvus":
        if previous is None:
            settings.update(chunk_preset_id="general", top_k=10, rerank=False, min_score=0.0, graph_top_k=20)
        if "reranker_config" in additional:
            raise ValueError("请在查询参数中使用 reranker_model")
        changes = KnowledgeSettings.model_validate(additional).model_dump(exclude_unset=True, exclude={"embedding_model_spec", "kb_type"})
        settings.update(changes)
    elif previous is None or additional:
        settings["_connection"] = seal(kind, additional)
    if "llm_model_spec" in payload.model_fields_set:
        settings["llm_model_spec"] = payload.llm_model_spec
    if "share_config" in payload.model_fields_set:
        settings["_share"] = normalize_share_config(payload.share_config, actor) if payload.share_config is not None else None
    settings["kb_type"] = kind
    validate_retrieval(KnowledgeSettings.model_validate(settings))
    return settings


def summary(base, level):
    settings = base.settings
    kind = settings.get("kb_type", "milvus")
    result = {
        "kb_id": base.kb_id,
        "name": base.name,
        "description": base.description,
        "kb_type": kind,
        "permission": level,
        "created_by": base.uid,
        "supports_documents": kind == "milvus",
        "supports_document_read": kind in {"milvus", "feishu"},
        "embedding_model_spec": settings.get("embedding_model_spec"),
        "llm_model_spec": settings.get("llm_model_spec"),
        "additional_params": KnowledgeSettings.model_validate(settings).model_dump(exclude_unset=True),
    }
    result.update(created_at=base.created_at, effective_permission=level, can_manage=level == "manage", status="已连接", metadata=result["additional_params"], query_params=settings.get("_query", {}))
    if kind == "milvus":
        result["query_params"] = {k: settings.get(ALIASES.get(k, k), o["default"]) for o in retrieval_config_options([]) if (k := o["key"])}
    if level == "manage":
        result["share_config"] = settings.get("_share")
    return result


async def create(db, uid, payload):
    actor = await principal(db, uid)
    if actor.role not in {"admin", "superadmin"}:
        raise PermissionError("需要知识库管理员角色")
    if payload.kb_type == "milvus" and not (payload.embedding_model_spec or "").strip():
        raise ValueError("embedding_model_spec 不能为空")
    settings = configure(payload, actor, payload.kb_type)
    await validate_departments(db, settings.get("_share"))
    settings["_managed"] = True
    base = await service.create_knowledge_base(db, uid=uid, name=payload.name, description=payload.description, embedding_model_spec=payload.embedding_model_spec if payload.kb_type == "milvus" else None, settings=settings)
    result = summary(base, "manage")
    await attach_stats(db, [result])
    return {**result, "files": {}}


async def update(db, scope, payload):
    base, actor, level = scope
    settings = configure(payload, actor, base.settings.get("kb_type", "milvus"), base.settings)
    if "share_config" in payload.model_fields_set:
        await validate_departments(db, settings.get("_share"))
    base.settings = {**settings, "_revision": settings.get("_revision", 0) + 1}
    base.name = payload.name
    base.description = payload.description
    async with translate_name_conflict(db):
        await db.commit()
    result = summary(base, level)
    await attach_stats(db, [result])
    return result


async def accessible(db, uid):
    actor = await principal(db, uid)
    rows = await db.scalars(select(KnowledgeBase).order_by(KnowledgeBase.created_at.desc()))
    results = [summary(row, level) for row in rows if (level := permission(actor, row))]
    await attach_stats(db, results)
    return results


async def attach_stats(db, results):
    """按可见库聚合。只统计当前已发布代次的分块。"""
    if not results:
        return
    by_id = {r["kb_id"]: r for r in results}
    for result in results:
        result["stats"] = {"file_count": 0, "folder_count": 0, "total_size": 0, "chunk_count": 0, "token_count": 0, "file_status_counts": {}}
    folder_counts = select(KnowledgeFolder.kb_id, func.count()).where(KnowledgeFolder.kb_id.in_(list(by_id))).group_by(KnowledgeFolder.kb_id)
    for kb, count in await db.execute(folder_counts):
        by_id[kb]["stats"]["folder_count"] = count
    token_count = KnowledgeFile.processing_params["_token_count"].as_integer()
    files = select(KnowledgeFile.kb_id, KnowledgeFile.status, func.count(), func.sum(KnowledgeFile.file_size), func.sum(token_count)).where(KnowledgeFile.kb_id.in_(list(by_id))).group_by(KnowledgeFile.kb_id, KnowledgeFile.status)
    for kb, status, count, size, tokens in await db.execute(files):
        info = by_id[kb]["stats"]
        info["file_count"] += count
        info["file_status_counts"][status] = count
        info["total_size"] += size
        if status in {"indexed", "extracting", "extracted"}:
            info["token_count"] += tokens or 0
    chunks = (
        select(KnowledgeChunk.kb_id, func.count())
        .join(KnowledgeFile, KnowledgeChunk.file_id == KnowledgeFile.file_id)
        .where(KnowledgeChunk.kb_id.in_(list(by_id)), KnowledgeChunk.generation == KnowledgeFile.index_generation, KnowledgeFile.status.in_(["indexed", "extracting", "extracted"]))
        .group_by(KnowledgeChunk.kb_id)
    )
    for kb, count in await db.execute(chunks):
        by_id[kb]["stats"]["chunk_count"] = count
    for result in results:
        info = result["stats"]
        result["row_count"] = info["row_count"] = info["file_count"] + info["folder_count"]
        counts = info["file_status_counts"]
        info["pending_parse_count"] = counts.get("uploaded", 0) + counts.get("failed", 0)
        info["pending_index_count"] = counts.get("parsed", 0)
        info["processing_count"] = sum(counts.get(k, 0) for k in ("parsing", "indexing", "extracting"))


async def stats(db, uid):
    bases = await accessible(db, uid)
    ids = [base["kb_id"] for base in bases]
    counts = await db.execute(select(KnowledgeFile.status, func.count(), func.sum(KnowledgeFile.file_size)).where(KnowledgeFile.kb_id.in_(ids)).group_by(KnowledgeFile.status))
    rows = counts.all()
    return {"knowledge_bases": len(ids), "files": sum(r[1] for r in rows), "bytes": sum(r[2] for r in rows), "by_status": {r[0]: r[1] for r in rows}}


ALIASES = {"final_top_k": "top_k", "similarity_threshold": "min_score", "use_reranker": "rerank", "use_graph_retrieval": "enable_graph", "recall_top_k": "candidate_limit"}


def options(values):
    return {ALIASES.get(k, k): v for k, v in values.items()}


async def query_config(db, base):
    kind = base.settings.get("kb_type", "milvus")
    if kind in CONNECTORS:
        config = CONNECTORS[kind].get_query_params_config()
        current = base.settings.get("_query", {})
    else:
        catalog = await service.list_models(db, category="rerank")
        models = [f"{entry['provider_id']}:{m['model_id']}" for entry in catalog.values() for m in entry.get("models", [])]
        config = {"type": "milvus", "options": retrieval_config_options(models)}
        current = KnowledgeSettings.model_validate(base.settings).model_dump()
    for option in config.get("options", []):
        key = option["key"]
        if kind == "milvus":
            key = ALIASES.get(key, key)
        if key in current:
            option["default"] = current[key]
    return config


async def save_query(db, base, params):
    kind = base.settings.get("kb_type", "milvus")
    current = base.settings
    if kind in CONNECTORS:
        allowed = {item["key"] for item in CONNECTORS[kind].get_query_params_config()["options"]}
        if params.keys() - allowed:
            raise ValueError("无效的连接器查询参数")
        changes = {"_query": {**current.get("_query", {}), **params}}
    else:
        values = options(params)
        if values.keys() - (KnowledgeSearchOptions.model_fields.keys() | {"top_k", "candidate_limit"}) or "file_ids" in values:
            raise ValueError("无效的持久化检索参数")
        validated = KnowledgeSettings.model_validate({**current, **values})
        if validated.rerank and not validated.reranker_model and (base.settings.get("_managed") or "use_reranker" in params):
            raise ValueError("启用重排时请指定 reranker_model")
        if validated.rerank and validated.reranker_model:
            await service.get_enabled_model(db, validated.reranker_model, category="rerank")
        validate_retrieval(validated)
        changes = validated.model_dump(include=set(values))
    base.settings = {**current, **changes, "_revision": current.get("_revision", 0) + 1}
    await db.commit()
    return {"data": params, "message": "success"}


async def query(db, base, text, meta):
    if base.settings.get("kb_type", "milvus") in CONNECTORS:
        from backend.services.knowledge_service.connectors import query as external_query

        return await external_query(base, text, meta)
    values = options(meta)
    limit = values.pop("top_k", None)
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 100):
        raise ValueError("返回条数必须为 1 到 100")
    if values.get("rerank", base.settings.get("rerank")) and not values.get("reranker_model", base.settings.get("reranker_model")) and (base.settings.get("_managed") or "use_reranker" in meta):
        raise ValueError("启用重排时请指定 reranker_model")
    result = await service.search_chunks(db, uid=base.uid, kb_id=base.kb_id, query=text, limit=limit, options=KnowledgeSearchOptions.model_validate(values))
    hits = result["hits"]
    for hit in hits:
        hit["metadata"] = {**(hit.get("source") or {}), "source": hit.get("file_name"), **{k: hit[k] for k in ("file_id", "chunk_id", "chunk_index") if k in hit}}
        if values.get("include_distances", base.settings.get("include_distances", True)):
            hit["distance"] = hit.get("score")
        if hit.get("score_type") in {"bm25", "hybrid"}:
            hit[hit["score_type"] + "_score"] = hit["score"]
    return hits
