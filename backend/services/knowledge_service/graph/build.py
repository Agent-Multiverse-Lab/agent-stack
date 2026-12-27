"""持久化逐块抽取结果，按代次投影实体和三元组，融合图谱与文本召回。"""

import asyncio
import json
from collections import defaultdict
from hashlib import sha256

import json_repair
import networkx as nx
from sqlalchemy import select

from backend.infrastructure.database.models import KnowledgeBase, KnowledgeChunk, KnowledgeFile
from backend.services.knowledge_service import operations as service
from backend.services.knowledge_service.graph.normalize import DEFAULT_TRIPLE_EXTRACTION_PROMPT, normalize_entity_name, normalize_extraction_result
from backend.services.knowledge_service.retrieval import source_for


def key(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:32]


def entity_key(entity):
    return key(normalize_entity_name(entity["text"]), entity["label"])


def evidence(chunk):
    result = chunk.extraction or {}
    entities = {entity_key(e): e for e in result.get("entities", [])}
    triples = {}
    for link in result.get("relations", []):
        left, right = entity_key(link["source"]), entity_key(link["target"])
        triples[key(left, link["label"], right)] = (left, right, link["label"])
    return entities, triples


async def current(db, kb_id, *, file_ids=None, published=True, limit=None):
    q = (
        select(KnowledgeChunk, KnowledgeFile)
        .join(KnowledgeFile, KnowledgeFile.file_id == KnowledgeChunk.file_id)
        .where(KnowledgeChunk.kb_id == kb_id, KnowledgeFile.kb_id == kb_id, KnowledgeChunk.generation == KnowledgeFile.index_generation)
    )
    if published:
        q = q.where(KnowledgeFile.status == "extracted")
    if file_ids is not None:
        q = q.where(KnowledgeFile.file_id.in_(file_ids))
    return (await db.execute(q.order_by(KnowledgeChunk.file_id, KnowledgeChunk.chunk_index).limit(limit))).all()


async def extract_pending(db, lease, uid, file, chunks, config):
    pending = [row for row in chunks if row.extraction is None]
    if not pending:
        return
    model_ref = await service._require_chat_model_ref(db, config.get("model_spec"))
    provider, model_id = model_ref.split(":", 1)
    model = await service.load_chat_model(provider_id=provider, model_id=model_id, db=db)
    template = DEFAULT_TRIPLE_EXTRACTION_PROMPT + "\n" + str(config.get("schema", "")) + "\n文本：\n"
    params = config.get("model_params", {})

    async def extract(row):
        for attempt in range(3):
            try:
                async with asyncio.timeout(config.get("timeout_seconds", 60)):
                    response = await model.ainvoke(template + row.content, **params)
                result = normalize_extraction_result(json_repair.loads(response.content), "llm")
                return result, None
            except Exception as exc:
                if attempt == 2:
                    return None, str(exc)[:500] or type(exc).__name__

    batch_size = config.get("concurrency_count", 1)
    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        results = await asyncio.gather(*(extract(chunk) for chunk in batch))
        task, _ = await lease.file(db, uid, file.kb_id, file.file_id, "extract")
        if task.cancel_requested:
            raise ValueError("图谱构建已取消")
        for chunk, (result, error) in zip(batch, results, strict=True):
            chunk.extraction = result
            chunk.extraction_error = error
        task.stage = "extracting"
        await db.commit()


def projection(chunks, file):
    nodes, edges = {}, {}
    for chunk in chunks:
        source = {**source_for(file, chunk.location), "chunk_index": chunk.chunk_index}
        entities, triples = evidence(chunk)
        for identity, e in entities.items():
            nodes.setdefault(identity, {"entity_id": file.index_generation + ":" + identity, "name": e["text"], "type": e["label"], "description": json.dumps(e["attributes"], ensure_ascii=False), "source": source})
        for identity, (left, right, label) in triples.items():
            edges.setdefault(identity, {"relation_id": file.index_generation + ":" + identity, "source_entity_id": nodes[left]["entity_id"], "target_entity_id": nodes[right]["entity_id"], "type": label, "source": source})
    return nodes, edges


async def clear_projection(db, uid, file, *, drop_results):
    await service.get_graph_store().delete_by_file(kb_id=file.kb_id, file_id=file.file_id)
    collection = service._entity_collection_name(uid, file.kb_id)
    for name in (collection, collection + "_triple"):
        await service._get_knowledge("milvus").delete(collection_name=name, filter=f'file_id == "{file.file_id}"')
    if drop_results:
        for row, _ in await current(db, file.kb_id, file_ids=[file.file_id], published=False):
            row.extraction = row.extraction_error = None


async def clear_file(db, lease, uid, kb_id, file_id):
    await service.KnowledgeWorkspaceRepository(db).require_base(uid, kb_id, lock=True)
    task, file = await lease.file(db, uid, kb_id, file_id, "extract")
    if task.cancel_requested:
        raise ValueError("清图已取消")
    await clear_projection(db, uid, file, drop_results=True)
    task, file = await lease.file(db, uid, kb_id, file_id, "extract")
    file.status = "indexed"
    service._complete_file(task, file, cleared=True)
    await db.commit()
    return {"file_id": file_id, "status": "indexed"}


async def project(db, lease, uid, kb_id, file, task):
    base = await db.get(KnowledgeBase, kb_id)
    config = base.settings.get("_graph", {}).get("extractor_options", {"model_spec": base.settings.get("llm_model_spec")})
    chunks = [c for c, _ in await current(db, kb_id, file_ids=[file.file_id], published=False)]
    if not chunks:
        raise ValueError("没有当前代次分块")
    if task.payload.get("mode") != "all_vectors":
        await extract_pending(db, lease, uid, file, chunks, config)
    failed = sum(c.extraction is None for c in chunks)
    if failed:
        raise ValueError(f"{failed} 个分块抽取失败或尚未抽取")
    nodes, edges = projection(chunks, file)
    binding = await service._require_binding(db, uid, kb_id)
    store = service._get_knowledge("milvus")
    graph = service.get_graph_store()
    collection = service._entity_collection_name(uid, kb_id)
    groups = []
    for name, items in ((collection, nodes), (collection + "_triple", edges)):
        if not items:
            continue
        rows = []
        texts = []
        for item in items.values():
            if "entity_id" in item:
                identity = item["entity_id"]
                text = item["name"]
                description = item["description"]
            else:
                identity = item["relation_id"]
                text = " ".join([nodes[item["source_entity_id"].split(":")[1]]["name"], item["type"], nodes[item["target_entity_id"].split(":")[1]]["name"]])
                description = text
            texts.append(text)
            rows.append(
                {
                    "id": identity,
                    "name": text.encode()[:512].decode(errors="ignore"),
                    "entity_type": item["type"].encode()[:64].decode(errors="ignore"),
                    "description": description.encode()[:65535].decode(errors="ignore"),
                    "file_id": file.file_id,
                }
            )
        embedding, _, _ = await service._create_embedding_service(db, binding.embedding_model_spec, expected_dimension=binding.embedding_dimension, batch_size=binding.embedding_batch_size)
        for row, vector in zip(rows, await embedding.embed_texts(texts), strict=True):
            row["entity_embeding"] = vector
        groups.append((name, rows))

    # 外部投影只在文件与任务仍归本租约时执行。重试复用稳定 ID 和逐块抽取结果。
    base = await service.KnowledgeWorkspaceRepository(db).require_base(uid, kb_id, lock=True)
    if edges and not base.settings.get("_triple_index"):
        base.settings = {**base.settings, "_triple_index": True}
    task, file = await lease.file(db, uid, kb_id, file.file_id, "extract")
    if task.cancel_requested:
        raise ValueError("图谱构建已取消")
    await graph.delete_by_file(kb_id=kb_id, file_id=file.file_id)
    await graph.upsert_entities(kb_id=kb_id, file_id=file.file_id, entities=list(nodes.values()))
    await graph.create_relations(kb_id=kb_id, file_id=file.file_id, relations=list(edges.values()))
    for name, rows in groups:
        await store.upsert_entities(collection_name=name, dimension=binding.embedding_dimension, rows=rows)
    task, file = await lease.file(db, uid, kb_id, file.file_id, "extract")
    file.status = "extracted"
    counts = {"entity_count": len(nodes), "relation_count": len(edges)}
    service._complete_file(task, file, **counts)
    await db.commit()
    return counts


def rank(rows, seeds, hits, settings):
    graph = nx.Graph()
    mentions = defaultdict(list)
    triples = {}
    visible = {}
    for chunk, file in rows:
        entities, edges = evidence(chunk)
        for identity in entities:
            if len(graph) >= settings.graph_max_nodes and identity not in graph:
                continue
            graph.add_node(identity)
            visible[file.index_generation + ":" + identity] = identity
            mentions[chunk.chunk_id].append(identity)
        for identity, (left, right, _) in edges.items():
            if left in graph and right in graph:
                triples[file.index_generation + ":" + identity] = (left, right)
                graph.add_edge(left, right)
    weights = defaultdict(float)
    for hit in hits:
        for identity in mentions.get(hit["id"], []):
            weights[identity] += max(0, hit["distance"]) * 0.3
    for hit in seeds:
        identity = hit["id"]
        if identity in visible:
            weights[visible[identity]] += max(0, hit["distance"])
        for endpoint in triples.get(identity, ()):
            weights[endpoint] += max(0, hit["distance"]) * 0.8
    if not sum(weights.values()):
        return []
    frontier = set(weights)
    reachable = set(frontier)
    for _ in range(settings.graph_hops):
        frontier = {n for start in frontier for n in graph[start]} - reachable
        reachable.update(frontier)
    scores = nx.pagerank(graph.subgraph(reachable), alpha=settings.ppr_damping, personalization=weights, max_iter=500)
    ranked = []
    for chunk, file in rows:
        score = sum(scores.get(n, 0) for n in mentions[chunk.chunk_id])
        if score <= 0:
            continue
        meta = {**chunk.location, "file_name": file.original_file_name}
        ranked.append(
            {"id": chunk.chunk_id, "graph_score": score, "source": source_for(file, meta), "entity": {"chunk_id": chunk.chunk_id, "file_id": file.file_id, "chunk_index": chunk.chunk_index, "chunk": chunk.content, "metadata": meta}}
        )
    return sorted(ranked, key=lambda h: -h["graph_score"])[: settings.graph_top_k]


def rrf(hits, graph_hits, weight):
    combined = {}
    for source, items, multiplier in (("chunk", hits, 1), ("graph", graph_hits, weight)):
        for i, hit in enumerate(items, 1):
            item = combined.setdefault(hit["id"], {**hit, "score_type": "fusion", "fusion_sources": [], "fusion_score": 0})
            item["fusion_score"] += multiplier / (60 + i)
            item["distance"] = item["fusion_score"]
            item["fusion_sources"].append(source)
            if source == "graph":
                item["graph_score"] = hit["graph_score"]
    return sorted(combined.values(), key=lambda h: -h["fusion_score"])


async def fuse(db, binding, store, query, vector, hits, settings, file_ids):
    if vector is None:
        embedding, _, _ = await service._create_embedding_service(db, binding.embedding_model_spec, expected_dimension=binding.embedding_dimension, batch_size=binding.embedding_batch_size)
        vector = await embedding.embed_query(query)
    collection = service._entity_collection_name(binding.uid, binding.kb_id)
    seeds = []
    for name, k in ((collection, settings.graph_entity_top_k), (collection + "_triple", settings.graph_triple_top_k)):
        seeds.extend(await store.search_entities(collection_name=name, vector=vector, limit=k))
    rows = await current(db, binding.kb_id, file_ids=file_ids, limit=settings.graph_max_nodes)
    ranked = await asyncio.to_thread(rank, rows, seeds, hits, settings)
    if any(v.strip() for v in (settings.required_terms, settings.excluded_terms, settings.exact_phrase)):
        # 图召回也使用 Milvus 的分词过滤，避免以字面匹配替代 TEXT_MATCH。
        allowed = await store.matching_chunks(binding.collection_name, service.text_filter(settings, file_ids), ranked)
        ranked = [hit for hit in ranked if hit["id"] in allowed]
    return rrf(hits, ranked, settings.graph_weight) if ranked else hits
