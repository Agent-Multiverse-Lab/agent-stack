"""任务中心。上传和手动批处理在同一张任务表中排队。"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select

from backend.database.models import KnowledgeTask
from backend.database.repositories.knowledge_workspace_repository import KnowledgeWorkspaceRepository
from backend.knowledge.rag_eval.evaluator import RetrievalEvaluator
from backend.knowledge.rag_eval.types import RetrievalDataset


def task_data(row):
    return {
        "task_id": row.task_id,
        "kb_id": row.kb_id,
        "operation": row.operation,
        "status": row.status,
        "stage": row.stage or row.status,
        "file_ids": row.payload.get("file_ids", []),
        "file_names": row.payload.get("file_names", {}),
        "total": len(row.payload.get("file_ids", row.payload.get("samples", []))),
        "completed": len(row.results),
        "failed": sum(not item["success"] for item in row.results),
        "results": row.results,
        "report": row.report,
        "error": row.error,
        "attempts": row.attempts,
        "cancel_requested": row.cancel_requested,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
    }


async def list_tasks(db, uid, kb_id=None, *, status=None, operation=None, limit=100, offset=0):
    if kb_id is not None:
        await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id)
    query = select(KnowledgeTask).where(KnowledgeTask.uid == uid)
    for column, value in [
        (KnowledgeTask.kb_id, kb_id),
        (KnowledgeTask.status, status),
        (KnowledgeTask.operation, operation),
    ]:
        if value is not None:
            query = query.where(column == value)
    rows = await db.scalars(
        query.order_by(KnowledgeTask.created_at.desc(), KnowledgeTask.task_id.desc()).limit(limit).offset(offset)
    )
    return [task_data(row) for row in rows]


async def _owned(db, uid, task_id, *, kb_id=None, lock=False):
    query = select(KnowledgeTask).where(KnowledgeTask.task_id == task_id, KnowledgeTask.uid == uid)
    if kb_id is not None:
        query = query.where(KnowledgeTask.kb_id == kb_id)
    row = (await db.scalars(query.with_for_update() if lock else query)).one_or_none()
    if row is None:
        raise LookupError("任务不存在")
    return row


async def get_task(db, uid, task_id):
    return task_data(await _owned(db, uid, task_id))


def stage_task(db, uid, kb_id, operation, payload, *, task_id=None):
    """只加入当前事务。调用者负责在文件元数据就绪后一起提交。"""
    row = KnowledgeTask(
        task_id=task_id or uuid4().hex,
        kb_id=kb_id,
        uid=uid,
        operation=operation,
        payload=payload,
        status="pending",
        stage="queued",
        results=[],
    )
    db.add(row)
    return row


async def guard_manual_operation(db, uid, kb_id, file_id=None):
    """同步接口与任务创建遵循同一把知识库锁，防止两个入口处理同一文件。"""
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id, lock=True)
    for active in await repo.tasks(uid, kb_id, active=True):
        if file_id is None or file_id in active.payload.get("file_ids", []):
            raise ValueError("存在未完成的处理任务，请先在任务中心查看或取消")


async def create_task(db, uid, kb_id, operation, payload):
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id, lock=True)
    file_ids = payload.get("file_ids", [])
    if len(file_ids) != len(set(file_ids)):
        raise ValueError("文件不能重复")
    if file_ids:
        files = await repo.files(kb_id, file_ids)
        if any(item.status in {"parsing", "indexing", "extracting"} for item in files):
            raise ValueError("文件正在处理中")
        payload = {**payload, "file_names": {item.file_id: item.original_file_name for item in files}}
        for task in await repo.tasks(uid, kb_id, active=True):
            if set(task.payload.get("file_ids", [])) & set(file_ids):
                raise ValueError("选中文件已有未完成的处理任务")
    if operation == "evaluate":
        dataset = RetrievalDataset.from_dict({**payload, "uid": uid, "kb_id": kb_id})
        RetrievalEvaluator(retrieve=lambda *_: None, ks=payload["ks"])
        # 所有人工标注必须来自当前库，防止以别库 Chunk ID 产生误导性报告。
        await repo.files(
            kb_id,
            list({chunk.rsplit(":", 1)[0] for sample in dataset.samples for chunk in sample.relevant_chunk_ids}),
        )
    row = stage_task(db, uid, kb_id, operation, payload)
    await db.commit()
    return task_data(row)


async def cancel_task(db, uid, task_id, *, kb_id=None):
    row = await _owned(db, uid, task_id, kb_id=kb_id, lock=True)
    if row.status == "pending":
        row.status = row.stage = "cancelled"
        row.finished_at = datetime.now(UTC)
    elif row.status == "running":
        # 当前文件仍在操作对象存储，继续占用文件直到退出。
        row.cancel_requested = True
    await db.commit()
    return task_data(row)


async def retry_parse(db, uid, task_id):
    row = await _owned(db, uid, task_id)
    if row.operation != "parse" or row.status not in {"failed", "cancelled"}:
        raise ValueError("仅支持重试失败或取消的解析任务")
    succeeded = {item["file_id"] for item in row.results if item["success"]}
    remaining = [file_id for file_id in row.payload["file_ids"] if file_id not in succeeded]
    if not remaining:
        raise ValueError("没有待重试的文件")
    return await create_task(db, uid, row.kb_id, "parse", {"file_ids": remaining})
