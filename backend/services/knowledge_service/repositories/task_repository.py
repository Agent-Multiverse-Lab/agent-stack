"""以任务记录为持久队列，短事务领取、续租并保存进度。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import and_, func, or_, select, update

from backend.infrastructure.database.models import KnowledgeBase, KnowledgeFile, KnowledgeTask
from backend.services.knowledge_service.repositories.knowledge_repository import personal_access

LEASE_SECONDS = 120
MAX_ATTEMPTS = 3
_PROCESSING = {"parse": "parsing", "index": "indexing", "extract": "extracting"}


def _expired(row):
    expires = row.lease_expires_at
    # SQLite 的 DateTime 不携带时区，PostgreSQL 返回带时区的时间。
    if expires is None:
        return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    return expires <= datetime.now(UTC)


def visible_tasks(uid, *, kb_id=None, operation=None, q=None):
    query = select(KnowledgeTask).join(KnowledgeBase).where(KnowledgeTask.uid == uid, personal_access(uid))
    if kb_id is not None:
        query = query.where(KnowledgeTask.kb_id == kb_id)
    if operation is not None:
        query = query.where(KnowledgeTask.operation == operation)
    if keyword := (q or "").strip():
        query = query.where(or_(*(
            column.icontains(keyword, autoescape=True)
            for column in (KnowledgeTask.task_id, KnowledgeTask.kb_id, KnowledgeBase.name)
        )))
    return query


async def list_owned(db, uid, kb_id, *, status, operation, limit, offset, q=None):
    query = visible_tasks(uid, kb_id=kb_id, operation=operation, q=q).add_columns(KnowledgeBase.name)
    if status is not None:
        query = query.where(KnowledgeTask.status == status)
    return await db.execute(query.order_by(KnowledgeTask.created_at.desc(), KnowledgeTask.task_id.desc()).limit(limit).offset(offset))


async def count_owned(db, uid, kb_id, *, operation, q):
    query = visible_tasks(uid, kb_id=kb_id, operation=operation, q=q)
    rows = await db.execute(query.with_only_columns(KnowledgeTask.status, func.count()).group_by(KnowledgeTask.status))
    return {status: count for status, count in rows}


async def require_owned(db, uid, task_id, *, kb_id=None, lock=False):
    query = visible_tasks(uid, kb_id=kb_id).where(KnowledgeTask.task_id == task_id)
    if lock:
        query = query.with_for_update(of=KnowledgeTask).execution_options(populate_existing=True)
    row = (await db.scalars(query)).one_or_none()
    if row is None:
        raise LookupError("任务不存在")
    return row


class LeaseLost(RuntimeError):
    """任务已被另一个执行进程接管。"""


@dataclass(frozen=True)
class TaskLease:
    task_id: str
    token: str

    async def lock(self, db):
        row = (
            await db.scalars(
                select(KnowledgeTask)
                .where(
                    KnowledgeTask.task_id == self.task_id,
                    KnowledgeTask.status == "running",
                    KnowledgeTask.lease_token == self.token,
                    KnowledgeTask.lease_expires_at > datetime.now(UTC),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        # 等待行锁期间也可能过期，获得锁后再次核对时间。
        if row is None or _expired(row):
            raise LeaseLost(self.task_id)
        return row

    async def file(self, db, uid, kb_id, file_id, operation, *, start=False):
        task = await self.lock(db)
        chained = operation == "index" and task.operation == "parse" and file_id in task.payload.get("parsed_ids", [])
        if (task.uid, task.kb_id) != (uid, kb_id) or (task.operation != operation and not chained) or file_id not in task.payload["file_ids"]:
            raise LeaseLost(self.task_id)
        query = (
            select(KnowledgeFile)
            .join(KnowledgeBase)
            .where(
                KnowledgeFile.kb_id == kb_id,
                KnowledgeFile.file_id == file_id,
                KnowledgeBase.uid == uid,
            )
            .with_for_update(of=KnowledgeFile)
            .execution_options(populate_existing=True)
        )
        file = (await db.scalars(query)).one_or_none()
        if file is None:
            raise LookupError("文件已删除或不可访问")
        if file.processing_task_id != (None if start else self.task_id):
            raise LeaseLost(self.task_id)
        if _expired(task):
            raise LeaseLost(self.task_id)
        if start:
            if any(item["file_id"] == file_id for item in task.results):
                raise LeaseLost(self.task_id)
            file.processing_task_id = self.task_id
        elif file.status != _PROCESSING[operation]:
            raise LeaseLost(self.task_id)
        return task, file

    async def progress(self, db, stage):
        row = await self.lock(db)
        row.stage = stage
        await db.commit()

    async def renew(self, db):
        row = await self.lock(db)
        row.lease_expires_at = datetime.now(UTC) + timedelta(seconds=LEASE_SECONDS)
        await db.commit()


def finish(row, *, error=None, report=None):
    if row.cancel_requested:
        row.status = "cancelled"
    elif error or any(not item["success"] for item in row.results):
        row.status = "failed"
    else:
        row.status = "completed"
    row.stage = row.status
    row.error, row.report, row.finished_at = error, report, datetime.now(UTC)
    row.lease_token = row.lease_expires_at = None


async def claim_next(db) -> KnowledgeTask | None:
    now = datetime.now(UTC)
    expired = and_(
        KnowledgeTask.status == "running",
        or_(KnowledgeTask.lease_expires_at.is_(None), KnowledgeTask.lease_expires_at <= now),
    )
    row = (await db.scalars(select(KnowledgeTask).where(or_(KnowledgeTask.status == "pending", expired)).order_by(KnowledgeTask.created_at, KnowledgeTask.task_id).limit(1).with_for_update(skip_locked=True))).one_or_none()
    if row is None:
        return None
    if row.status == "running":
        # 最后一份文件与结果同事务提交。进程可能在更新整批终态之前退出，
        # 即使已用完尝试次数也应从持久结果收尾，不能把已发布的文件判为失败。
        files = row.payload.get("file_ids")
        if files and set(files) == {item.get("file_id") for item in row.results}:
            finish(row)
            await db.commit()
            return None
        # 只重放拥有独立产物和发布校验的操作。未归属的旧版在途任务也可恢复。
        transient = _PROCESSING.get(row.operation)
        if row.operation == "parse" and row.payload.get("parsed_ids"):
            await db.execute(
                update(KnowledgeFile)
                .where(KnowledgeFile.kb_id == row.kb_id, KnowledgeFile.processing_task_id == row.task_id, KnowledgeFile.status == "indexing", KnowledgeFile.file_id.in_(row.payload["parsed_ids"]))
                .values(status="parsed", processing_task_id=None)
            )
        if transient:
            await db.execute(
                update(KnowledgeFile)
                .where(
                    KnowledgeFile.kb_id == row.kb_id,
                    KnowledgeFile.file_id.in_(row.payload["file_ids"]),
                    KnowledgeFile.status == transient,
                    or_(
                        KnowledgeFile.processing_task_id == row.task_id,
                        KnowledgeFile.processing_task_id.is_(None),
                    ),
                )
                .values(
                    status=row.payload.get("source_status", {"index": "parsed", "extract": "indexed"}.get(row.operation, "failed")),
                    processing_task_id=None,
                    error_message="任务执行进程失联，请检查处理结果",
                )
            )
        if row.cancel_requested or (row.operation not in {"parse", "index", "benchmark", "evaluation_run"} and not row.payload.get("recoverable")) or row.attempts >= MAX_ATTEMPTS:
            finish(row, error="任务执行进程失联")
            await db.commit()
            return None
    row.status, row.stage = "running", row.operation
    row.started_at = row.started_at or now
    row.lease_token = uuid4().hex
    row.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
    row.attempts += 1
    await db.commit()
    return row
