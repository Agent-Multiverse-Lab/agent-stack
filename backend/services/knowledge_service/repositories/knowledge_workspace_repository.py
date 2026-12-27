"""知识库目录、文件和任务的 PostgreSQL 读写。"""

from contextlib import asynccontextmanager

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import KnowledgeBase, KnowledgeFile, KnowledgeFolder, KnowledgeTask
from backend.services.knowledge_service.errors import KnowledgeConflict
from backend.services.knowledge_service.names import name_key, normalize_name

_NAME_CONFLICTS = {
    "uq_knowledge_base_owner_name": "已有同名知识库",
    "uq_knowledge_folder_sibling": "此目录下已有同名文件夹",
    "uq_knowledge_file_sibling": "此目录下已有同名文件",
}


@asynccontextmanager
async def translate_name_conflict(db):
    """只翻译已知的唯一约束，保留其他数据库异常。"""
    try:
        yield
    except IntegrityError as exc:
        await db.rollback()
        cause = exc.orig.__cause__ or exc.orig
        constraint = getattr(cause, "constraint_name", None) or getattr(
            getattr(cause, "diag", None), "constraint_name", None
        )
        if constraint in _NAME_CONFLICTS:
            raise KnowledgeConflict(_NAME_CONFLICTS[constraint]) from exc
        raise


class KnowledgeWorkspaceRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def require_base(self, uid: str, kb_id: str, *, lock: bool = False):
        statement = select(KnowledgeBase).where(KnowledgeBase.kb_id == kb_id, KnowledgeBase.uid == uid)
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        base = (await self.session.execute(statement)).scalar_one_or_none()
        if base is None:
            raise LookupError("知识库不存在")
        return base

    async def available_name(self, kb_id, parent_id, name, *, excluding=None):
        """在库写锁中检查文件与文件夹的统一名称空间，不改写历史名称。"""
        name = normalize_name(name)
        for identity, column, parent, base in (
            (KnowledgeFolder.folder_id, KnowledgeFolder.name, KnowledgeFolder.parent_id, KnowledgeFolder.kb_id),
            (KnowledgeFile.file_id, KnowledgeFile.original_file_name, KnowledgeFile.folder_id, KnowledgeFile.kb_id),
        ):
            query = select(identity, column).where(base == kb_id, parent == parent_id)
            if any(key != excluding and name_key(value) == name_key(name) for key, value in await self.session.execute(query)):
                raise KnowledgeConflict("此目录下已有同名文件或文件夹")
        return name

    async def folders(self, kb_id: str):
        query = select(KnowledgeFolder).where(KnowledgeFolder.kb_id == kb_id).order_by(KnowledgeFolder.name)
        return list(await self.session.scalars(query))

    async def folder(self, kb_id: str, folder_id: str | None):
        if folder_id is None:
            return None
        query = select(KnowledgeFolder).where(
            KnowledgeFolder.kb_id == kb_id, KnowledgeFolder.folder_id == folder_id
        )
        row = (await self.session.scalars(query)).one_or_none()
        if row is None:
            raise LookupError("文件夹不存在")
        return row

    async def files(self, kb_id: str, file_ids: list[str], *, lock=False):
        query = select(KnowledgeFile).where(KnowledgeFile.kb_id == kb_id, KnowledgeFile.file_id.in_(file_ids))
        if lock:
            query = (
                query.order_by(KnowledgeFile.file_id).with_for_update().execution_options(populate_existing=True)
            )
        rows = list(await self.session.scalars(query))
        if len(rows) != len(file_ids):
            raise LookupError("文件不存在或不属于当前知识库")
        return rows

    async def pending_ids(self, kb_id, statuses, excluded):
        query = (
            select(KnowledgeFile.file_id)
            .where(
                KnowledgeFile.kb_id == kb_id,
                KnowledgeFile.status.in_(statuses),
                KnowledgeFile.file_id.not_in(excluded),
            )
            .order_by(KnowledgeFile.created_at, KnowledgeFile.file_id)
        )
        return list(await self.session.scalars(query))

    async def folder_has_files(self, kb_id: str, folder_id: str) -> bool:
        query = select(KnowledgeFile.file_id).where(
            KnowledgeFile.kb_id == kb_id, KnowledgeFile.folder_id == folder_id
        )
        return (await self.session.scalars(query.limit(1))).first() is not None

    async def lock_tasks_for_deletion(self, kb_id):
        query = (
            select(KnowledgeTask.task_id)
            .where(KnowledgeTask.kb_id == kb_id, KnowledgeTask.status.in_(["pending", "running"]))
            .order_by(KnowledgeTask.task_id)
            .with_for_update()
        )
        await self.session.execute(query)

    async def tasks(self, uid: str, kb_id: str, *, active: bool = False):
        statement = select(KnowledgeTask).where(KnowledgeTask.uid == uid, KnowledgeTask.kb_id == kb_id)
        if active:
            statement = statement.where(KnowledgeTask.status.in_(["pending", "running"]))
        else:
            statement = statement.order_by(KnowledgeTask.created_at.desc()).limit(100)
        return list(await self.session.scalars(statement))

    async def task(self, task_id: str, *, lock: bool = False):
        statement = select(KnowledgeTask).where(KnowledgeTask.task_id == task_id)
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        row = (await self.session.scalars(statement)).one_or_none()
        if row is None:
            raise LookupError("任务不存在")
        return row
