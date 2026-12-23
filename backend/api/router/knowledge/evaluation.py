"""评估集 JSONL、生成/恢复和运行报告。"""

import json
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.dependencies.knowledge import Database, Manage, Read, require_admin
from backend.api.responses.knowledge import KnowledgeRoute
from backend.database.models import KnowledgeDataset, KnowledgeTask
from backend.database.repositories.knowledge_workspace_repository import KnowledgeWorkspaceRepository
from backend.exception.knowledge_exception import KnowledgeConflict
from backend.knowledge.access import authorize
from backend.knowledge.evaluation.jobs import Question, require_dataset
from backend.knowledge.imports import require_documents
from backend.service.task_service import stage_task, task_data

router = APIRouter(dependencies=[Depends(require_admin)], prefix="/evaluation", tags=["knowledge"], route_class=KnowledgeRoute)
KB = "/knowledge-bases/{kb_id}"
DATA = KB + "/datasets"
RUNS = KB + "/runs"


class Generate(BaseModel):
    name: str = Field(default="自动生成评估数据集", min_length=1, max_length=100)
    description: str = ""
    count: int = Field(10, ge=1, le=100)
    neighbors_count: int = Field(1, ge=0, le=10)
    concurrency_count: int = Field(10, ge=1, le=20)
    llm_model_spec: str = Field(min_length=1)
    generation_mode: Literal["vector", "graph_enhanced"] = "vector"
    graph_expand_top_k: int = Field(1, ge=1, le=3)


class Run(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    dataset_id: str = Field(min_length=1)
    name: str | None = Field(None, min_length=1, max_length=100)
    retrieval_config: dict = Field(default_factory=dict, alias="model_config")


def summary(row):
    return {
        "dataset_id": row.dataset_id,
        "name": row.name,
        "kb_id": row.kb_id,
        "count": len(row.items),
        "has_gold_chunks": any(i.get("gold_chunk_ids") for i in row.items),
        "has_gold_answers": any(i.get("gold_answer") for i in row.items),
        "description": (row.generation_params or {}).get("description", ""),
    }


@router.post(DATA + "/upload")
async def upload(scope: Manage, db: Database, file: UploadFile, name: str = Form(min_length=1, max_length=255), description: str = Form("")):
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
    ids = {cid.rsplit(":", 1)[0] for item in items for cid in item["gold_chunk_ids"]}
    if ids and scope[0].settings.get("kb_type", "milvus") == "milvus":
        await KnowledgeWorkspaceRepository(db).files(scope[0].kb_id, list(ids))
    row = KnowledgeDataset(dataset_id=uuid4().hex, kb_id=scope[0].kb_id, name=name, items=items, generation_params={"description": description})
    db.add(row)
    await db.commit()
    return summary(row)


@router.get(DATA)
async def datasets(scope: Read, db: Database):
    return [summary(row) for row in await db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.kb_id == scope[0].kb_id).order_by(KnowledgeDataset.created_at.desc()))]


@router.get(DATA + "/{dataset_id}")
async def dataset(scope: Read, db: Database, dataset_id: str, page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=500)):
    row = await require_dataset(db, scope[0].kb_id, dataset_id)
    return {**summary(row), "items": row.items[(page - 1) * page_size : page * page_size]}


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


@router.delete("/datasets/{dataset_id}")
async def remove(user: AuthenticatedUser, db: Database, dataset_id: str):
    row = await scoped_dataset(db, user.uid, dataset_id, True)
    for task in await db.scalars(jobs(row.kb_id)):
        if task.payload["dataset_id"] == dataset_id and (task.status in {"running", "pending"} or task.operation == "evaluation_run"):
            raise KnowledgeConflict("评估集仍有任务或评估记录")
    await db.delete(row)
    await db.commit()
    return {"dataset_id": dataset_id}


async def enqueue(db, base, row, run=None):
    if not run and not (row.generation_params or {}).get("llm_model_spec"):
        raise ValueError("上传的数据集不能继续生成")
    for task in await db.scalars(jobs(base.kb_id).where(KnowledgeTask.status.in_(["pending", "running"]))):
        if task.payload["dataset_id"] == row.dataset_id and (task.operation == "benchmark" or not run):
            raise KnowledgeConflict("评估集正在使用")
    total = len(row.items) if run else row.generation_params["count"] - len(row.items)
    if total <= 0:
        raise KnowledgeConflict("没有待处理题目")
    payload = {"dataset_id": row.dataset_id, "total": total, "name": run.name if run else row.name}
    if run:
        payload["config"] = run.retrieval_config
    task = stage_task(db, base.uid, base.kb_id, "evaluation_run" if run else "benchmark", payload)
    await db.commit()
    return {"job_id": task.task_id, "run_id": task.task_id if run else None, "dataset_id": row.dataset_id}


@router.post(DATA + "/generate", status_code=202)
async def generate(scope: Manage, db: Database, payload: Generate):
    base = scope[0]
    require_documents(base)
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
    return {**data, "run_id": row.task_id, "dataset_id": row.payload["dataset_id"], "name": row.payload["name"]}


@router.get(RUNS)
async def runs(scope: Read, db: Database):
    return [overview(t) for t in await db.scalars(jobs(scope[0].kb_id, "evaluation_run"))]


async def get_run(db, base, run_id):
    row = await db.scalar(jobs(base.kb_id, "evaluation_run").where(KnowledgeTask.task_id == run_id))
    if row is None:
        raise LookupError("评估记录不存在")
    return row


@router.get(RUNS + "/{run_id}")
async def report(scope: Read, db: Database, run_id: str, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=500), result_filter: Literal["success", "failed"] | None = None):
    row = await get_run(db, scope[0], run_id)
    items = [i for i in row.results if not result_filter or i["success"] == (result_filter == "success")]
    return {**overview(row), "results": items[(page - 1) * page_size : page * page_size], "filtered": len(items)}


@router.delete(RUNS + "/{run_id}")
async def remove_run(scope: Manage, db: Database, run_id: str):
    row = await get_run(db, scope[0], run_id)
    if row.status in {"running", "pending"}:
        raise KnowledgeConflict("请先取消任务")
    await db.delete(row)
    await db.commit()
    return {"run_id": run_id}
