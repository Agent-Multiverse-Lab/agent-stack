"""以任务记录为持久队列，短事务领取、续租并保存进度。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import and_, or_, select, update

from backend.database.models import KnowledgeFile, KnowledgeTask

LEASE_SECONDS = 120
MAX_ATTEMPTS = 3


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
        if row is None:
            raise LeaseLost(self.task_id)
        return row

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
    row = (
        await db.scalars(
            select(KnowledgeTask)
            .where(or_(KnowledgeTask.status == "pending", expired))
            .order_by(KnowledgeTask.created_at, KnowledgeTask.task_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
    ).one_or_none()
    if row is None:
        return None
    if row.status == "running":
        # 只自动重放有产物归属校验的解析。其余操作可能已写入外部系统。
        transient = {"parse": "parsing", "index": "indexing", "extract": "extracting"}.get(row.operation)
        if transient:
            await db.execute(
                update(KnowledgeFile)
                .where(
                    KnowledgeFile.kb_id == row.kb_id,
                    KnowledgeFile.file_id.in_(row.payload["file_ids"]),
                    KnowledgeFile.status == transient,
                )
                .values(status="failed", error_message="任务执行进程失联，请检查处理结果")
            )
        if row.cancel_requested or row.operation != "parse" or row.attempts >= MAX_ATTEMPTS:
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
