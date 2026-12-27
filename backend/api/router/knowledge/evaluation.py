"""评估集 JSONL、生成/恢复和运行报告。"""

import json
from itertools import batched
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, Query, Response, UploadFile
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import load_only

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.dependencies.knowledge import Database, Manage, Read, require_admin
from backend.api.responses.knowledge import KnowledgeRoute
from backend.api.router.knowledge.schemas import Generate, Question, Run
from backend.infrastructure.database.models import KnowledgeChunk, KnowledgeDataset, KnowledgeFile, KnowledgeTask
from backend.services.knowledge_service.access import authorize
from backend.services.knowledge_service.errors import KnowledgeConflict
from backend.services.knowledge_service.evaluation.jobs import require_dataset
from backend.services.knowledge_service.imports import require_documents
from backend.services.knowledge_service.tasks import stage_task, task_data
from backend.services.model_service.service import get_enabled_model

router = APIRouter(dependencies=[Depends(require_admin)], prefix="/evaluation", tags=["knowledge"], route_class=KnowledgeRoute)
KB = "/knowledge-bases/{kb_id}"
DATA = KB + "/datasets"
RUNS = KB + "/runs"


def summary(row, task=None):
    params = row.generation_params or {}
    target = params.get("count", len(row.items))
    status = task.status if task else None
    return {
        "dataset_id": row.dataset_id,
        "name": row.name,
        "kb_id": row.kb_id,
        "created_at": row.created_at,
        "count": len(row.items),
        "target_count": target,
        "generation_mode": params.get("generation_mode"),
        "generation_status": status,
        "generation_job_id": task.task_id if task else None,
        "generation_error": task.error if task else None,
        "cancel_requested": task.cancel_requested if task else False,
        "can_resume": bool(params.get("llm_model_spec")) and len(row.items) < target and status not in {"pending", "running"},
        "has_gold_chunks": any(i.get("gold_chunk_ids") for i in row.items),
        "has_gold_answers": any(i.get("gold_answer") for i in row.items),
        "description": params.get("description", ""),
    }


def published_chunks(kb_id):
    return (
        select(KnowledgeChunk.chunk_id)
        .join(KnowledgeFile, KnowledgeChunk.file_id == KnowledgeFile.file_id)
        .where(
            KnowledgeChunk.kb_id == kb_id,
            KnowledgeFile.kb_id == kb_id,
            KnowledgeChunk.generation == KnowledgeFile.index_generation,
            KnowledgeFile.status.in_(["indexed", "extracting", "extracted"]),
        )
    )


@router.post(DATA + "/upload")
async def upload(scope: Manage, db: Database, file: UploadFile, name: str = Form(min_length=1, max_length=255), description: str = Form("")):
    name = name.strip()
    if not name:
        raise ValueError("评估集名称不能为空")
    content = await file.read(10 * 1024 * 1024 + 1)
    if len(content) > 10 * 1024 * 1024:
        raise ValueError("评估集超过 10 MiB")
    items = []
    for n, line in enumerate(content.decode("utf-8-sig").splitlines(), 1):
        if line.strip():
            try:
                items.append(Question.model_validate_json(line).model_dump())
            except ValueError as exc:
                raise ValueError(f"第 {n} 行格式错误") from exc
    if not items:
        raise ValueError("评估集不能为空")
    ids = {cid for item in items for cid in item["gold_chunk_ids"]}
    if ids and scope[0].settings.get("kb_type", "milvus") == "milvus":
        for batch in batched(ids, 1000):
            found = await db.scalars(published_chunks(scope[0].kb_id).where(KnowledgeChunk.chunk_id.in_(batch)))
            if len(found.all()) != len(batch):
                raise LookupError("标注片段不存在或不属于当前知识库的已发布版本")
    row = KnowledgeDataset(dataset_id=uuid4().hex, kb_id=scope[0].kb_id, name=name, items=items, generation_params={"description": description})
    db.add(row)
    await db.commit()
    return summary(row)


def dataset_rows(kb_id):
    """同一次查询取题目和最新生成任务，恢复生成后不混用上一次的进度或错误。"""
    return (
        select(KnowledgeDataset, KnowledgeTask)
        .outerjoin(
            KnowledgeTask,
            and_(
                KnowledgeTask.kb_id == KnowledgeDataset.kb_id,
                KnowledgeTask.operation == "benchmark",
                KnowledgeTask.payload["dataset_id"].as_string() == KnowledgeDataset.dataset_id,
            ),
        )
        .options(load_only(KnowledgeTask.status, KnowledgeTask.cancel_requested, KnowledgeTask.error))
        .where(KnowledgeDataset.kb_id == kb_id)
        .distinct(KnowledgeDataset.created_at, KnowledgeDataset.dataset_id)
        .order_by(KnowledgeDataset.created_at.desc(), KnowledgeDataset.dataset_id, KnowledgeTask.created_at.desc(), KnowledgeTask.task_id)
    )


@router.get(DATA)
async def datasets(scope: Read, db: Database):
    return [summary(row, task) for row, task in await db.execute(dataset_rows(scope[0].kb_id))]


@router.get(DATA + "/{dataset_id}")
async def dataset(scope: Read, db: Database, dataset_id: str, page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=500)):
    result = (await db.execute(dataset_rows(scope[0].kb_id).where(KnowledgeDataset.dataset_id == dataset_id))).one_or_none()
    if result is None:
        raise LookupError("评估集不存在")
    row, task = result
    return {**summary(row, task), "items": row.items[(page - 1) * page_size : page * page_size]}


async def scoped_dataset(db, uid, dataset_id, manage=False):
    kb_id = await db.scalar(select(KnowledgeDataset.kb_id).where(KnowledgeDataset.dataset_id == dataset_id))
    if not kb_id:
        raise LookupError("评估集不存在")
    await authorize(db, uid, kb_id, manage=manage, lock=manage)
    return await require_dataset(db, kb_id, dataset_id)


@router.get("/datasets/{dataset_id}/download")
async def download(user: AuthenticatedUser, db: Database, dataset_id: str):
    row = await scoped_dataset(db, user.uid, dataset_id)
    return Response("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in row.items), media_type="application/x-ndjson", headers={"Content-Disposition": f'attachment; filename="{row.dataset_id}.jsonl"'})


def jobs(kb_id, operation=None):
    q = select(KnowledgeTask).where(KnowledgeTask.kb_id == kb_id, KnowledgeTask.operation.in_(["benchmark", "evaluation_run"]))
    if operation:
        q = q.where(KnowledgeTask.operation == operation)
    return q.order_by(KnowledgeTask.created_at.desc())


def dataset_jobs(row):
    return select(KnowledgeTask.task_id).where(
        KnowledgeTask.kb_id == row.kb_id,
        KnowledgeTask.operation.in_(["benchmark", "evaluation_run"]),
        KnowledgeTask.payload["dataset_id"].as_string() == row.dataset_id,
    )


@router.delete("/datasets/{dataset_id}")
async def remove(user: AuthenticatedUser, db: Database, dataset_id: str):
    row = await scoped_dataset(db, user.uid, dataset_id, True)
    conflict = dataset_jobs(row).where(or_(KnowledgeTask.status.in_(["pending", "running"]), KnowledgeTask.operation == "evaluation_run"))
    if await db.scalar(conflict.limit(1)):
        raise KnowledgeConflict("评估集仍有任务或评估记录")
    await db.delete(row)
    await db.commit()
    return {"dataset_id": dataset_id}


async def validate_models(db, config):
    if config.get("judge_llm") and not config.get("answer_llm"):
        raise ValueError("指定评判模型时必须指定答案生成模型")
    for key in ("answer_llm", "judge_llm"):
        ref = config.get(key)
        if ref is None or ref == "":
            continue
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError("无效的模型标识")
        await get_enabled_model(db, ref, category="chat")


async def enqueue(db, base, row, run=None):
    params = row.generation_params or {}
    if not run and not params.get("llm_model_spec"):
        raise ValueError("上传的数据集不能继续生成")
    active = dataset_jobs(row).where(KnowledgeTask.status.in_(["pending", "running"]))
    if run:
        active = active.where(KnowledgeTask.operation == "benchmark")
    if await db.scalar(active.limit(1)):
        raise KnowledgeConflict("评估集正在使用")
    if run and len(row.items) < params.get("count", 0):
        raise KnowledgeConflict("请先完成评估集生成")
    total = len(row.items) if run else params["count"] - len(row.items)
    if total <= 0:
        raise KnowledgeConflict("没有待处理题目")
    payload = {"dataset_id": row.dataset_id, "total": total, "name": run.name if run and run.name else row.name}
    if run:
        await validate_models(db, run.retrieval_config)
        payload["config"] = run.retrieval_config
    else:
        require_documents(base)
        graph = params.get("generation_mode") == "graph_enhanced"
        available = published_chunks(base.kb_id).where(KnowledgeFile.status.in_(["extracted"] if graph else ["indexed", "extracted"]))
        if not await db.scalar(available.limit(1)):
            raise KnowledgeConflict("请先完成图谱索引" if graph else "请先索引文件")
        await get_enabled_model(db, params["llm_model_spec"], category="chat")
    task = stage_task(db, base.uid, base.kb_id, "evaluation_run" if run else "benchmark", payload)
    await db.commit()
    return {"job_id": task.task_id, "run_id": task.task_id if run else None, "dataset_id": row.dataset_id}


@router.post(DATA + "/generate", status_code=202)
async def generate(scope: Manage, db: Database, payload: Generate):
    base = scope[0]
    row = KnowledgeDataset(kb_id=base.kb_id, dataset_id=uuid4().hex, name=payload.name, items=[], generation_params=payload.model_dump())
    db.add(row)
    return await enqueue(db, base, row)


@router.post(DATA + "/{dataset_id}/resume", status_code=202)
async def resume(scope: Manage, db: Database, dataset_id: str):
    return await enqueue(db, scope[0], await require_dataset(db, scope[0].kb_id, dataset_id))


@router.post(RUNS, status_code=202)
async def run(scope: Manage, db: Database, payload: Run):
    return await enqueue(db, scope[0], await require_dataset(db, scope[0].kb_id, payload.dataset_id), payload)


def overview(row):
    data = task_data(row)
    data.pop("results")
    # 检索配置也可能包含连接器的扩展参数。仅读取可展示的模型引用。
    config = row.payload.get("config", {})
    models = {key: config[key] for key in ("answer_llm", "judge_llm") if isinstance(config.get(key), str) and config[key]}
    if "answer_llm" in models:
        models.setdefault("judge_llm", models["answer_llm"])
    return {**data, "run_id": row.task_id, "dataset_id": row.payload["dataset_id"], "name": row.payload["name"], "model_config": models}


@router.get(RUNS)
async def runs(scope: Read, db: Database):
    return [overview(t) for t in await db.scalars(jobs(scope[0].kb_id, "evaluation_run"))]


async def get_run(db, base, run_id):
    row = await db.scalar(jobs(base.kb_id, "evaluation_run").where(KnowledgeTask.task_id == run_id))
    if row is None:
        raise LookupError("评估记录不存在")
    return row


ResultFilter = Literal["all", "success", "failed", "answer_errors", "errors_or_low_recall"]


def matches_result(item, result_filter):
    if result_filter in {None, "all"}:
        return True
    if result_filter in {"success", "failed"}:
        return item["success"] == (result_filter == "success")
    if not item["success"]:
        return False
    detail = item["detail"]
    metrics = detail["metrics"]
    answer_error = metrics.get("score", 1) <= 0.5
    if result_filter == "answer_errors":
        return answer_error
    missed = bool(detail.get("gold_chunk_ids")) and not detail["retrieved_chunks"]
    return answer_error or missed or metrics.get("recall@10", 1) < 1


@router.get(RUNS + "/{run_id}")
async def report(scope: Read, db: Database, run_id: str, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=500), result_filter: ResultFilter | None = None):
    row = await get_run(db, scope[0], run_id)
    items = [i for i in row.results if matches_result(i, result_filter)]
    return {**overview(row), "results": items[(page - 1) * page_size : page * page_size], "filtered": len(items)}


@router.delete(RUNS + "/{run_id}")
async def remove_run(scope: Manage, db: Database, run_id: str):
    row = await get_run(db, scope[0], run_id)
    if row.status in {"running", "pending"}:
        raise KnowledgeConflict("请先取消任务")
    await db.delete(row)
    await db.commit()
    return {"run_id": run_id}
