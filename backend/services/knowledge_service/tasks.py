"""任务中心。上传和手动批处理在同一张任务表中排队。"""

from datetime import UTC, datetime
from uuid import uuid4

from backend.infrastructure.database.models import KnowledgeTask
from backend.services.knowledge_service.errors import KnowledgeConflict
from backend.services.knowledge_service.rag_eval.evaluator import RetrievalEvaluator
from backend.services.knowledge_service.rag_eval.types import RetrievalDataset
from backend.services.knowledge_service.repositories.knowledge_workspace_repository import KnowledgeWorkspaceRepository
from backend.services.knowledge_service.repositories.task_repository import count_owned, list_owned, require_owned


def task_data(row):
    return {
        "task_id": row.task_id,
        "kb_id": row.kb_id,
        "operation": row.operation,
        "status": row.status,
        "stage": row.stage or row.status,
        "file_ids": row.payload.get("file_ids", []),
        "file_names": row.payload.get("file_names", {}),
        "total": row.payload.get("total", len(row.payload.get("file_ids", row.payload.get("samples", [])))),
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


async def list_tasks(db, uid, kb_id=None, *, status=None, operation=None, limit=100, offset=0, q=None, include_kb_name=False):
    if kb_id is not None:
        await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id)
    rows = await list_owned(db, uid, kb_id, status=status, operation=operation, limit=limit, offset=offset, q=q)
    if include_kb_name:
        return [{**task_data(row), "kb_name": name} for row, name in rows]
    return [task_data(row) for row, _ in rows]


async def task_summary(db, uid, kb_id=None, *, operation=None, q=None):
    if kb_id is not None:
        await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id)
    return {"status_counts": await count_owned(db, uid, kb_id, operation=operation, q=q)}


async def get_task(db, uid, task_id):
    return task_data(await require_owned(db, uid, task_id))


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
            raise KnowledgeConflict("存在未完成的处理任务，请先在任务中心查看或取消")


_ELIGIBLE = {
    "parse": {"uploaded", "failed"},
    "index": {"parsed"},
    "extract": {"indexed", "extracted"},
    "delete": {"uploaded", "failed", "parsed", "indexed", "extracted"},
}


def check_revision(file, expected_revision):
    if file.status not in {"parsed", "indexed", "extracted"} or not file.markdown_object_name:
        raise KnowledgeConflict("当前文档状态不允许编辑或重新解析")
    if file.markdown_revision != expected_revision:
        raise KnowledgeConflict("文档已更新，请刷新后重试")


async def create_task(db, uid, kb_id, operation, payload, *, all_pending=False):
    repo = KnowledgeWorkspaceRepository(db)
    base = await repo.require_base(uid, kb_id, lock=True)
    if base.settings.get("kb_type", "milvus") != "milvus" and operation != "evaluate":
        raise ValueError("只读知识库不支持文档任务")
    if operation == "parse":
        payload = {**payload, "auto_index": payload.get("params", {}).get("auto_index", base.settings.get("auto_index", False))}
    if operation != "evaluate":
        if operation not in _ELIGIBLE:
            raise ValueError("不支持的文档任务")
        active = await repo.tasks(uid, kb_id, active=True)
        file_ids = payload.get("file_ids", [])
        if len(file_ids) != len(set(file_ids)):
            raise ValueError("文件不能重复")
        requested = set(file_ids)
        if not all_pending and not file_ids:
            raise ValueError("请选择文件")
        files = await repo.files(kb_id, file_ids, lock=True) if file_ids else []
        busy = set()
        for task in active:
            selected = set(task.payload.get("file_ids", []))
            busy.update(selected)
            if all_pending:
                matches = task.payload.get("all_pending")
            else:
                matches = requested == selected and not task.payload.get("all_pending")
            if (
                matches
                and operation in {"parse", "index"}
                and operation == task.operation
                and payload.get("params", {}) == task.payload.get("params", {})
                and payload.get("auto_index", False) == task.payload.get("auto_index", False)
                and not task.cancel_requested
                and "expected_revision" not in payload
                and "expected_revision" not in task.payload
                and "retry_of" not in payload
                and "retry_of" not in task.payload
            ):
                await db.commit()
                return task_data(task)
        if all_pending:
            if operation not in {"parse", "index"}:
                raise ValueError("只支持批量解析或索引")
            file_ids = await repo.pending_ids(kb_id, _ELIGIBLE[operation], busy)
            if not file_ids:
                raise KnowledgeConflict("没有待处理的文件")
            payload = {**payload, "all_pending": True, "file_ids": file_ids}
            files = await repo.files(kb_id, file_ids, lock=True)
        if requested & busy:
            raise KnowledgeConflict("选中文件已有未完成的处理任务")
        if "expected_revision" in payload:
            if operation != "parse" or len(files) != 1:
                raise ValueError("请指定单份文档重新解析")
            check_revision(files[0], payload["expected_revision"])
            payload = {**payload, "source_status": files[0].status}
        elif any(item.status not in ({"parsed"} if item.file_id in payload.get("parsed_ids", []) else _ELIGIBLE[operation]) for item in files):
            raise KnowledgeConflict("选中文件的状态不允许该操作")
        payload = {**payload, "file_names": {item.file_id: item.original_file_name for item in files}}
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
    row = await require_owned(db, uid, task_id, kb_id=kb_id, lock=True)
    return await cancel_locked(db, row)


async def cancel_locked(db, row):
    """调用方已校验任务归属和访问权限并持有行锁。"""
    if row.status == "pending":
        row.status = row.stage = "cancelled"
        row.finished_at = datetime.now(UTC)
    elif row.status == "running":
        # 当前文件仍在操作对象存储，继续占用文件直到退出。
        row.cancel_requested = True
    await db.commit()
    return task_data(row)


async def retry_parse(db, uid, task_id):
    row = await require_owned(db, uid, task_id)
    return await retry_authorized_parse(db, row)


async def retry_authorized_parse(db, row):
    """沿用原文件快照和解析检查点，任务仍由库所有者持有。"""
    task_id, uid = row.task_id, row.uid
    if row.operation != "parse" or row.status not in {"failed", "cancelled"}:
        raise ValueError("仅支持重试失败或取消的解析任务")
    succeeded = {item["file_id"] for item in row.results if item["success"]}
    remaining = [file_id for file_id in row.payload["file_ids"] if file_id not in succeeded]
    if not remaining:
        raise ValueError("没有待重试的文件")
    payload = {"file_ids": remaining, "retry_of": task_id, "params": {**row.payload.get("params", {}), "auto_index": row.payload.get("auto_index", False)}}
    parsed_ids = [file_id for file_id in remaining if file_id in row.payload.get("parsed_ids", [])]
    if parsed_ids:
        payload["parsed_ids"] = parsed_ids
    if "content" in row.payload:
        payload["content"] = row.payload["content"]
    if "expected_revision" in row.payload and not parsed_ids:
        payload["expected_revision"] = row.payload["expected_revision"]
    return await create_task(db, uid, row.kb_id, "parse", payload)
