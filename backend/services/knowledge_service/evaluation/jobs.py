"""数据集生成和评估按题提交，租约接管跳过已保存的题目。"""

import asyncio
from typing import Annotated

import json_repair
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from backend.infrastructure.database.models import KnowledgeBase, KnowledgeDataset
from backend.services.knowledge_service import catalog
from backend.services.knowledge_service import operations as service
from backend.services.knowledge_service.errors import KnowledgeConflict
from backend.services.knowledge_service.evaluation.evaluator import aggregate_metrics, evaluate_question
from backend.services.knowledge_service.graph.build import current
from backend.services.knowledge_service.repositories.task_repository import LeaseLost


class Question(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=2000)
    gold_chunk_ids: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list, max_length=500)
    gold_answer: str | None = None


async def model(db, spec):
    provider, model_id = (await service._require_chat_model_ref(db, spec)).split(":", 1)
    return await service.load_chat_model(provider_id=provider, model_id=model_id, db=db)


async def require_dataset(db, kb_id, dataset_id, lock=False):
    q = select(KnowledgeDataset).where(KnowledgeDataset.kb_id == kb_id, KnowledgeDataset.dataset_id == dataset_id)
    row = await db.scalar(q.with_for_update().execution_options(populate_existing=True) if lock else q)
    if not row:
        raise LookupError("评估集不存在")
    return row


def build_benchmark_generation_prompt(ctx_items: list[tuple[str, str]]) -> str:
    """构造“基于上下文生成问题与标准答案”的 JSON 输出提示词。"""
    context_text = "\n\n".join([f"片段ID={cid}\n{content}" for cid, content in ctx_items])
    return "你将基于以下上下文生成一个可由上下文准确回答的问题与标准答案。仅返回一个JSON对象，不要包含其他文字。键为 query、gold_answer、gold_chunk_ids。gold_chunk_ids 必须是上述上下文片段的ID子集。\n\n上下文：\n" + context_text + "\n"


async def generate(db, task, lease):
    base = await db.get(KnowledgeBase, task.kb_id)
    dataset = await require_dataset(db, task.kb_id, task.payload["dataset_id"])
    params = dataset.generation_params
    llm = await model(db, params["llm_model_spec"])
    corpus = [c for c, f in await current(db, task.kb_id, published=False) if f.status in {"indexed", "extracted"}]
    if not corpus:
        raise KnowledgeConflict("请先索引文件")
    known = {q["query"] for q in dataset.items}
    start = len(known)
    concurrency = params["concurrency_count"]

    async def generate_one(context):
        try:
            answer = await llm.ainvoke(build_benchmark_generation_prompt(list(context.items())))
            item = Question.model_validate(json_repair.loads(answer.content))
            item.gold_chunk_ids = [i for i in item.gold_chunk_ids if i in context]
            if item.gold_chunk_ids and item.gold_answer:
                return item.model_dump()
        except Exception:
            return None
        return None

    for attempt in range(0, params["count"] * 3, concurrency):
        if len(known) >= params["count"]:
            break
        if (await lease.lock(db)).cancel_requested:
            return None
        await db.commit()
        contexts = []
        for i in range(min(concurrency, params["count"] - len(known))):
            anchor = corpus[(start + attempt + i) % len(corpus)]
            context = {anchor.chunk_id: anchor.content}
            graph = params["generation_mode"] == "graph_enhanced"
            count = params["neighbors_count"] + (params["graph_expand_top_k"] if graph else 0)
            if count:
                neighbors = await catalog.query(db, base, anchor.content[:2000], {"final_top_k": count + 1, "use_graph_retrieval": graph, "use_reranker": False})
                for hit in neighbors:
                    context[hit["chunk_id"]] = hit["content"]
                    if len(context) >= count + 1:
                        break
            contexts.append(context)
        results = await asyncio.gather(*(generate_one(ctx) for ctx in contexts))
        row = await lease.lock(db)
        if row.cancel_requested:
            return None
        dataset = await require_dataset(db, task.kb_id, dataset.dataset_id, lock=True)
        for item in results:
            if item and item["query"] not in known:
                dataset.items = [*dataset.items, item]
                known.add(item["query"])
                row.results = [*row.results, {"success": True, "query": item["query"]}]
        await db.commit()
    if len(known) < params["count"]:
        raise ValueError("生成题目不足，已保留有效题目，可继续生成")
    return {"dataset_id": dataset.dataset_id, "count": len(known)}


async def evaluate(db, task, lease):
    dataset = await require_dataset(db, task.kb_id, task.payload["dataset_id"])
    base = await db.get(KnowledgeBase, task.kb_id)
    config = task.payload["config"]
    answer = config.get("answer_llm")
    judge = config.get("judge_llm") or answer
    answer_model = await model(db, answer) if answer else None
    judge_model = await model(db, judge) if judge else None
    options = {k: v for k, v in config.items() if k not in {"answer_llm", "judge_llm"}}

    async def retrieve(query):
        return await catalog.query(db, base, query, options)

    results = list(task.results)
    for item in dataset.items[len(results) :]:
        if (await lease.lock(db)).cancel_requested:
            return None
        await db.commit()
        try:
            data = await evaluate_question(
                retrieve=retrieve,
                question_data=item,
                retrieval_config=config,
                has_gold_chunks=bool(item.get("gold_chunk_ids")),
                has_gold_answers=bool(item.get("gold_answer")),
                judge_llm=judge_model,
                select_model_fn=lambda **kw: answer_model,
            )
            result = {"success": True, **data}
        except LeaseLost:
            raise
        except Exception as exc:
            result = {"success": False, "query": item["query"], "error": str(exc)[:500]}
        row = await lease.lock(db)
        results.append(result)
        row.results = list(results)
        await db.commit()
    retrieval_scores = [item["retrieval_scores"] for item in results if item.get("retrieval_scores")]
    answer_scores = [item["answer_scores"] for item in results if item.get("answer_scores")]
    metrics, score = aggregate_metrics(retrieval_scores, answer_scores, include_overall_score=True)
    return {"dataset_id": dataset.dataset_id, "metrics": metrics, "overall_score": score}
