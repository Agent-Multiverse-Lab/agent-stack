"""图谱构建控制与逐块证据视图。"""

from datetime import UTC, datetime
from typing import Literal

import networkx as nx
from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.dependencies.knowledge import Database, Manage, Read, require_admin
from backend.api.responses.knowledge import KnowledgeRoute
from backend.database.repositories.knowledge_workspace_repository import KnowledgeWorkspaceRepository
from backend.exception.knowledge_exception import KnowledgeConflict
from backend.knowledge.graph import build
from backend.knowledge.imports import require_documents
from backend.service import knowledge_catalog as catalog
from backend.service import knowledge_service as service
from backend.service import task_service

router = APIRouter(dependencies=[Depends(require_admin)], route_class=KnowledgeRoute)
graph = APIRouter(dependencies=[Depends(require_admin)], prefix="/graph", route_class=KnowledgeRoute, tags=["knowledge"])
ROOT = "/knowledge-bases/{kb_id}/graph-build"


class ExtractorOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_spec: str = Field(min_length=1)
    schema_text: str = Field("", alias="schema", max_length=16000)
    concurrency_count: int = Field(1, ge=1, le=1000)
    timeout_seconds: float = Field(60, gt=0, le=600, strict=True)
    model_params: dict = Field(default_factory=dict)


@router.post(ROOT + "/config")
async def configure(scope: Manage, db: Database, extractor_options: ExtractorOptions, extractor_type: str = Body("llm")):
    base, actor, _ = scope
    require_documents(base)
    previous = base.settings.get("_graph", {})
    if previous and extractor_type != previous["extractor_type"]:
        raise KnowledgeConflict("图谱抽取器类型已锁定")
    if extractor_type != "llm":
        raise ValueError("仅支持 llm 抽取器")
    if extractor_options.model_params.keys() - {"temperature", "top_p", "max_tokens", "seed", "extra_body"}:
        raise ValueError("仅支持生成采样参数和 extra_body")
    extra = extractor_options.model_params.get("extra_body", {})
    if not isinstance(extra, dict) or extra.keys() - {"enable_thinking"}:
        raise ValueError("extra_body 只支持 enable_thinking")
    await service._require_chat_model_ref(db, extractor_options.model_spec)
    now = datetime.now(UTC).isoformat()
    config = {"locked": True, "extractor_type": extractor_type, "extractor_options": extractor_options.model_dump(by_alias=True), "created_by": previous.get("created_by", actor.uid), "created_at": previous.get("created_at", now)}
    if previous:
        config.update(updated_at=now, updated_by=actor.uid)
    base.settings = {**base.settings, "_graph": config}
    await db.commit()
    return {"status": "success", "config": config}


@router.get(ROOT + "/status")
@router.get(ROOT + "/files/{file_id}/status")
async def status(scope: Read, db: Database, file_id: str | None = None):
    base = scope[0]
    if file_id:
        await KnowledgeWorkspaceRepository(db).files(base.kb_id, [file_id])
    rows = await build.current(db, base.kb_id, file_ids=[file_id] if file_id else None, published=False)
    indexed = sum(f.status == "extracted" for c, f in rows)
    entities = set()
    relations = set()
    for chunk, file in rows:
        if file.status == "extracted":
            nodes, edges = build.evidence(chunk)
            entities.update(nodes)
            relations.update(edges)
    tasks = await KnowledgeWorkspaceRepository(db).tasks(base.uid, base.kb_id)
    latest = next((t for t in tasks if t.operation == "extract"), None)
    return {
        "kb_id": base.kb_id,
        "configured": bool(base.settings.get("_graph")),
        "locked": bool(base.settings.get("_graph")),
        "pending_chunks": len(rows) - indexed,
        "indexed_chunks": indexed,
        "total_chunks": len(rows),
        "entity_count": len(entities),
        "relationship_count": len(relations),
        "build_job_status": latest.status if latest else None,
        "build_job_progress": round(100 * len(latest.results) / max(1, len(latest.payload["file_ids"]))) if latest else 0,
        "total": len(rows),
        "indexed": indexed,
        "extracted": sum(c.extraction is not None for c, f in rows),
        "failed": sum(bool(c.extraction_error) for c, f in rows),
        "config": base.settings.get("_graph"),
    }


@router.get(ROOT + "/failed-chunks")
async def failures(scope: Read, db: Database, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
    rows = await build.current(db, scope[0].kb_id, published=False)
    failed = [{"chunk_id": c.chunk_id, "file_id": c.file_id, "error": c.extraction_error or f.error_message} for c, f in rows if c.extraction_error or (f.status == "indexed" and c.extraction and f.error_message)]
    return {"kb_id": scope[0].kb_id, "items": failed[offset : offset + limit], "samples": failed[offset : offset + limit], "total": len(failed)}


async def schedule(db, base, file_id, mode):
    require_documents(base)
    repo = KnowledgeWorkspaceRepository(db)
    if any(t.operation == "extract" for t in await repo.tasks(base.uid, base.kb_id, active=True)):
        raise KnowledgeConflict("已有图谱任务")
    if mode == "index" and not base.settings.get("_graph"):
        raise ValueError("请先确认并锁定图谱抽取配置")
    if file_id:
        file = (await repo.files(base.kb_id, [file_id]))[0]
        if mode == "index" and not file.processing_params.get("_chunks"):
            raise ValueError("文件当前没有可构建的分块")
        ids = [file_id]
    else:
        rows = await build.current(db, base.kb_id, published=False)
        ids = sorted({f.file_id for c, f in rows if mode == "all_vectors" or (mode == "failed" and (c.extraction_error or f.error_message)) or (mode == "index" and f.status == "indexed")})
    if not ids:
        raise KnowledgeConflict("没有符合条件的分块")
    generations = {f.file_id: f.index_generation for f in await repo.files(base.kb_id, ids)}
    result = await task_service.create_task(db, base.uid, base.kb_id, "extract", {"file_ids": ids, "mode": mode, "recoverable": True, "generations": generations})
    return {**result, "job_id": result["task_id"]}


@router.post(ROOT + "/index", status_code=202)
async def start(scope: Manage, db: Database, file_id: str | None = Body(None, embed=True, min_length=1)):
    return await schedule(db, scope[0], file_id, "index")


@router.post(ROOT + "/reconcile", status_code=202)
async def reconcile(scope: Manage, db: Database, mode: Literal["failed", "all_vectors"] = Body("failed", embed=True)):
    return await schedule(db, scope[0], None, mode)


@router.post(ROOT + "/files/{file_id}/clear")
async def clear_file(scope: Manage, db: Database, file_id: str):
    return await schedule(db, scope[0], file_id, "clear")


@router.post(ROOT + "/reset")
async def reset(scope: Manage, db: Database, clear_extraction_result: bool = Body(True), clear_config: bool = Body(False)):
    base = scope[0]
    require_documents(base)
    await task_service.guard_manual_operation(db, base.uid, base.kb_id)
    repo = KnowledgeWorkspaceRepository(db)
    ids = await repo.pending_ids(base.kb_id, {"indexed", "extracted"}, set())
    for file in await repo.files(base.kb_id, ids, lock=True):
        await build.clear_projection(db, base.uid, file, drop_results=clear_extraction_result or clear_config)
        file.status, file.error_message = "indexed", None
    if clear_config:
        base.settings = {k: v for k, v in base.settings.items() if k != "_graph"}
    await db.commit()
    return {"status": "success", "files": len(ids)}


@graph.get("/list")
async def graph_list(user: AuthenticatedUser, db: Database):
    rows = await catalog.accessible(db, user.uid)
    return {"success": True, "data": [{"id": b["kb_id"], "name": b["name"], "type": "milvus", "description": b["description"], "status": b["status"], "created_at": b["created_at"], "metadata": b} for b in rows if b["supports_documents"]]}


async def snapshot(db, base, file_id=None, exclude_chunk=False):
    require_documents(base)
    graph_data = nx.MultiDiGraph()
    for chunk, file in await build.current(db, base.kb_id, file_ids=[file_id] if file_id else None):
        entities, triples = build.evidence(chunk)
        if not exclude_chunk:
            graph_data.add_node(chunk.chunk_id, name=chunk.content[:160], label="Chunk", file_id=file.file_id)
        for identity, entity in entities.items():
            graph_data.add_node(identity, name=entity["text"], label=entity["label"], attributes=entity["attributes"])
            if not exclude_chunk:
                graph_data.add_edge(chunk.chunk_id, identity, type="MENTIONS", chunk_id=chunk.chunk_id)
        for left, right, kind in triples.values():
            graph_data.add_edge(left, right, type=kind, chunk_id=chunk.chunk_id)
    return graph_data


@graph.get("/subgraph")
async def subgraph(scope: Read, db: Database, node_label: str = "*", max_depth: int = Query(2, ge=1, le=5), max_nodes: int = Query(100, ge=1, le=1000), exclude_chunk: bool = False, file_id: str | None = None):
    g = await snapshot(db, scope[0], file_id, exclude_chunk)
    seeds = [n for n, d in g.nodes.data() if node_label == "*" or node_label.casefold() in (d["name"] + " " + d["label"]).casefold()]
    chosen = dict.fromkeys(seeds[:max_nodes])
    if chosen and len(chosen) < max_nodes:
        for node in nx.multi_source_dijkstra_path_length(g.to_undirected(as_view=True), list(chosen), cutoff=max_depth):
            chosen[node] = None
            if len(chosen) >= max_nodes:
                break
    view = g.subgraph(chosen)
    return {"success": True, "data": {"nodes": [{"id": n, **d} for n, d in view.nodes.data()], "edges": [{"source": a, "target": b, **d} for a, b, d in view.edges.data()]}}


@graph.get("/labels")
async def labels(scope: Read, db: Database):
    data = await snapshot(db, scope[0])
    labels = sorted(set(nx.get_node_attributes(data, "label").values()))
    return {"success": True, "data": {"labels": labels}, "labels": labels}


@graph.get("/stats")
async def stats(scope: Read, db: Database):
    data = await snapshot(db, scope[0])
    stats = {"total_nodes": len(data), "total_edges": data.number_of_edges(), "entity_types": sorted(set(nx.get_node_attributes(data, "label").values()))}
    return {"success": True, "data": stats, "nodes": len(data), "edges": data.number_of_edges()}
