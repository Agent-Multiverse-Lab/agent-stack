from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.infrastructure.database.models import (
    AgentRun,
    AgentSession,
    AgentSessionRelation,
    Department,
    Knowledge,
    KnowledgeBase,
    KnowledgeEmbeddingBinding,
    KnowledgeFile,
    KnowledgeIdentity,
    User,
)


def effective_identity(uid):
    """工作台、个人库和工具都只采用当前启用的部门授权。"""
    role = case(
        (KnowledgeIdentity.role.in_(["admin", "superadmin"]), KnowledgeIdentity.role),
        (KnowledgeIdentity.is_department_admin.is_(True) & Department.id.is_not(None), "admin"),
        else_="user",
    )
    return (
        select(User.uid, role.label("role"), Department.id.label("department_id"))
        .outerjoin(KnowledgeIdentity, User.uid == KnowledgeIdentity.uid)
        .outerjoin(Department, (Department.id == KnowledgeIdentity.department_id) & Department.is_active.is_(True))
        .where(User.uid == uid, User.is_active.is_(True))
    )


def personal_access(uid):
    identity = effective_identity(uid)
    role = identity.where(identity.selected_columns.role.in_(["admin", "superadmin"])).correlate(None).exists()
    return (KnowledgeBase.uid == uid) & (KnowledgeBase.settings["_managed"].as_boolean().is_not(True) | role)


class KnowledgeBaseRepository:
    """读写用户知识库。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(
        self,
        *,
        kb_id: str,
        uid: str,
        name: str,
        description: str,
    ) -> KnowledgeBase:
        """创建知识库并刷新业务标识。"""
        knowledge_base = KnowledgeBase(
            kb_id=kb_id,
            uid=uid,
            name=name,
            description=description,
        )
        self.session.add(knowledge_base)
        await self.session.flush()
        return knowledge_base

    async def get_for_user(
        self,
        *,
        uid: str,
        kb_id: str,
        lock: bool = False,
    ) -> KnowledgeBase | None:
        """读取属于指定用户的知识库。"""
        statement = select(KnowledgeBase).where(KnowledgeBase.kb_id == kb_id, KnowledgeBase.uid == uid)
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def selected_for_run(self, *, uid: str, thread_id: str, run_id: str):
        """协作会话仅继承有效上级会话的选择。人工恢复沿用当前会话。"""
        relation = AgentSessionRelation
        parent = aliased(AgentSession)
        query = (
            select(
                AgentSession.agent_session_metadata,
                AgentRun.run_type,
                relation.id,
                parent.agent_session_metadata,
                select(AgentSessionRelation.id)
                .where(AgentSessionRelation.child_agent_session_id == AgentSession.id)
                .correlate(AgentSession)
                .exists(),
            )
            .select_from(AgentRun)
            .join(User, User.uid == AgentRun.uid)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .outerjoin(
                relation,
                (relation.child_agent_session_id == AgentSession.id)
                & (relation.uid == uid)
                & relation.deleted_at.is_(None),
            )
            .outerjoin(
                parent,
                (parent.id == relation.parent_agent_session_id)
                & (parent.uid == uid)
                & parent.deleted_at.is_(None),
            )
            .where(
                AgentRun.id == run_id,
                AgentRun.uid == uid,
                AgentRun.agent_status == "running",
                AgentRun.thread_id == thread_id,
                AgentSession.thread_id == thread_id,
                AgentSession.uid == uid,
                AgentSession.deleted_at.is_(None),
                User.is_active.is_(True),
            )
        )
        row = (await self.session.execute(query)).one_or_none()
        if row is None:
            return {}
        own, run_type, relation_id, inherited, had_relation = row
        if not relation_id and (had_relation or run_type == "subagent"):
            return {}
        metadata = inherited if relation_id else own
        selected = (metadata or {}).get("knowledge_base_ids")
        if not isinstance(selected, list) or not selected or not all(isinstance(k, str) for k in selected):
            return {}
        rows = await self.session.execute(
            select(KnowledgeBase.kb_id, KnowledgeBase.name).where(
                personal_access(uid),
                KnowledgeBase.status == "active",
                KnowledgeBase.kb_id.in_(selected),
            )
        )
        return dict(rows.all())

    async def list_for_user(self, *, uid: str) -> list[KnowledgeBase]:
        """按创建时间倒序列出用户知识库。"""
        result = await self.session.execute(select(KnowledgeBase).where(personal_access(uid)).order_by(KnowledgeBase.created_at.desc()))
        return list(result.scalars().all())


class KnowledgeFileRepository:
    """读写知识库文件及解析状态。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(
        self,
        *,
        file_id: str,
        kb_id: str,
        original_file_name: str,
        original_object_name: str,
        content_type: str,
        file_size: int,
        processing_params: dict | None = None,
        content_hash: str | None = None,
        folder_id: str | None = None,
    ) -> KnowledgeFile:
        """创建已上传的知识文件记录。"""
        from backend.services.knowledge_service.repositories.knowledge_workspace_repository import KnowledgeWorkspaceRepository

        original_file_name = await KnowledgeWorkspaceRepository(self.session).available_name(kb_id, folder_id, original_file_name)
        knowledge_file = KnowledgeFile(
            file_id=file_id,
            kb_id=kb_id,
            original_file_name=original_file_name,
            original_object_name=original_object_name,
            content_type=content_type,
            file_size=file_size,
            content_hash=content_hash,
            processing_params=processing_params or {},
            folder_id=folder_id,
            status="uploaded",
        )
        self.session.add(knowledge_file)
        await self.session.flush()
        return knowledge_file

    async def get_for_user(
        self,
        *,
        uid: str,
        kb_id: str,
        file_id: str,
    ) -> KnowledgeFile | None:
        """读取属于用户知识库的文件。"""
        result = await self.session.execute(
            select(KnowledgeFile)
            .join(
                KnowledgeBase,
                KnowledgeFile.kb_id == KnowledgeBase.kb_id,
            )
            .where(
                KnowledgeFile.file_id == file_id,
                KnowledgeFile.kb_id == kb_id,
                KnowledgeBase.uid == uid,
            )
        )
        return result.scalar_one_or_none()

    async def list_for_user(
        self,
        *,
        uid: str,
        kb_id: str,
    ) -> list[KnowledgeFile]:
        """按上传时间倒序列出用户知识库中的文件。"""
        result = await self.session.execute(
            select(KnowledgeFile)
            .join(
                KnowledgeBase,
                KnowledgeFile.kb_id == KnowledgeBase.kb_id,
            )
            .where(
                KnowledgeFile.kb_id == kb_id,
                KnowledgeBase.uid == uid,
            )
            .order_by(KnowledgeFile.created_at.desc())
        )
        return list(result.scalars().all())

    def _published_documents(self, kb_id: str, *, owner_filter):
        """文件名查询和原文读取共用同一发布边界，避免复用缓存中的旧状态。"""
        statement = (
            select(KnowledgeFile.file_id, KnowledgeFile.original_file_name)
            .join(KnowledgeBase, KnowledgeBase.kb_id == KnowledgeFile.kb_id)
            .where(
                owner_filter,
                KnowledgeBase.status == "active",
                func.coalesce(KnowledgeBase.settings["kb_type"].as_string(), "milvus") == "milvus",
                KnowledgeFile.kb_id == kb_id,
                KnowledgeFile.status.in_(["indexed", "extracting", "extracted"]),
                KnowledgeFile.markdown_object_name != "",
                KnowledgeFile.processing_params["_chunks"].as_string().is_(None)
                | (KnowledgeFile.processing_params["_chunks"].as_string() == KnowledgeFile.index_generation),
            )
        )
        return _PublishedDocuments(self.session, statement)

    def granted_documents(self, base: KnowledgeBase):
        """仅供已校验管理授权的单库使用。签发者的权限与库创建者的当前角色独立。"""
        return self._published_documents(base.kb_id, owner_filter=KnowledgeBase.uid == base.uid)

    async def published_document(self, uid: str, kb_id: str, file_id: str):
        files = self._published_documents(kb_id, owner_filter=personal_access(uid))
        return await files.document(file_id)

    async def search_published_files(self, uid: str, kb_id: str, query: str, offset: int, limit: int):
        files = self._published_documents(kb_id, owner_filter=personal_access(uid))
        return await files.search(query, offset, limit)

    async def published(self, uid, kb_id, file_ids, *, graph=False):
        """按命中文件读取最新发布信息，不使用会话缓存中的 ORM 对象。"""
        if not file_ids:
            return {}
        columns = (KnowledgeFile.file_id, KnowledgeFile.index_generation, KnowledgeFile.original_file_name, KnowledgeFile.markdown_revision, KnowledgeFile.processing_params["_chunks"].as_string().label("chunk_generation"))
        query = (
            select(*columns)
            .join(KnowledgeBase, KnowledgeBase.kb_id == KnowledgeFile.kb_id)
            .where(
                KnowledgeBase.uid == uid,
                KnowledgeFile.kb_id == kb_id,
                KnowledgeFile.status.in_(["extracted"] if graph else ["indexed", "extracting", "extracted"]),
                KnowledgeFile.file_id.in_(file_ids),
            )
        )
        return {row.file_id: row for row in await self.session.execute(query)}


class _PublishedDocuments:
    """仅能从构造时确定的单库范围继续筛选。每次查询重新检查发布状态。"""

    def __init__(self, session: AsyncSession, statement):
        self.session = session
        self._statement = statement

    async def document(self, file_id: str):
        query = self._statement.add_columns(
            KnowledgeFile.markdown_object_name, KnowledgeFile.markdown_revision, KnowledgeFile.index_generation,
        ).where(KnowledgeFile.file_id == file_id)
        return (await self.session.execute(query)).one_or_none()

    def _matching_documents(self, query: str):
        return self._statement.where(
            KnowledgeFile.original_file_name.icontains(query, autoescape=True)
        )

    async def count(self, query: str):
        documents = self._matching_documents(query).subquery()
        return await self.session.scalar(select(func.count()).select_from(documents))

    async def search(self, query: str, offset: int, limit: int, *, details: bool = False):
        statement = self._matching_documents(query)
        if details:
            statement = statement.add_columns(
                KnowledgeFile.content_type, KnowledgeFile.status, KnowledgeFile.file_size,
                KnowledgeFile.created_at, KnowledgeFile.updated_at,
            )
        statement = statement.order_by(KnowledgeFile.original_file_name, KnowledgeFile.file_id).offset(offset).limit(limit)
        return (await self.session.execute(statement)).all()


class KnowledgeRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_for_user(
        self,
        *,
        user_id: str,
        kind: str | None = None,
    ) -> list[Knowledge]:
        statement = select(Knowledge).where(Knowledge.user_id == int(user_id))
        if kind is not None:
            statement = statement.where(Knowledge.kind == kind)
        result = await self.session.execute(
            statement.order_by(
                Knowledge.updated_at.desc(),
                Knowledge.created_at.desc(),
            )
        )
        return list(result.scalars().all())


class KnowledgeEmbeddingBindingRepository:
    """读写知识库的 Embedding 持久绑定。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(
        self,
        *,
        uid: str,
        kb_id: str,
    ) -> KnowledgeEmbeddingBinding | None:
        """按用户和知识库标识读取绑定。"""
        return await self.session.get(
            KnowledgeEmbeddingBinding,
            (uid, kb_id),
        )

    async def create(
        self,
        *,
        uid: str,
        kb_id: str,
        collection_name: str,
        embedding_model_spec: str,
        embedding_dimension: int,
        embedding_batch_size: int,
    ) -> KnowledgeEmbeddingBinding:
        """创建并刷新知识库的首次模型绑定。"""
        binding = KnowledgeEmbeddingBinding(
            uid=uid,
            kb_id=kb_id,
            collection_name=collection_name,
            embedding_model_spec=embedding_model_spec,
            embedding_dimension=embedding_dimension,
            embedding_batch_size=embedding_batch_size,
        )
        self.session.add(binding)
        await self.session.flush()
        return binding
