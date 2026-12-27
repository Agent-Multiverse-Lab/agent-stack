"""外部存储清理和未发布产物的回收记录。"""

from uuid import uuid4

from sqlalchemy import func, select

from backend.infrastructure.database.models import KnowledgeCleanup, KnowledgeTask


def enqueue_cleanup(db, kind, *, wait_for_token=None, **payload):
    row = KnowledgeCleanup(id=uuid4().hex, kind=kind, payload=payload, wait_for_token=wait_for_token)
    db.add(row)
    return row


async def restore_cleanup(db, provisional):
    """接管者可能在旧请求抵达存储前就清理过一次。迟到写入返回后确保仍有回收记录。"""
    cleanup_id, kind, payload = provisional.id, provisional.kind, provisional.payload
    await db.rollback()
    pending = await db.get(KnowledgeCleanup, cleanup_id, with_for_update=True, populate_existing=True)
    if pending is None:
        enqueue_cleanup(db, kind, **payload)
    await db.commit()


async def claim_cleanup(db):
    # 产物上传前先记回收意图。发布时原子删除记录，租约被接管或终结后再回收未发布产物。
    active = (
        select(KnowledgeTask.task_id)
        .where(
            KnowledgeTask.lease_token == KnowledgeCleanup.wait_for_token,
            KnowledgeTask.status == "running",
        )
        .exists()
    )
    query = (
        select(KnowledgeCleanup)
        .where(KnowledgeCleanup.available_at <= func.now(), ~active)
        .order_by(KnowledgeCleanup.available_at, KnowledgeCleanup.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    return (await db.scalars(query)).one_or_none()
