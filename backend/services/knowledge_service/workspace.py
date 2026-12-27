"""知识库工作区的配置和目录。"""

from uuid import uuid4

from backend.infrastructure.database.models import KnowledgeFolder
from backend.infrastructure.observability import logger
from backend.services.knowledge_service.errors import KnowledgeConflict
from backend.services.knowledge_service.factory import KnowledgeFactory
from backend.services.knowledge_service.repositories.knowledge_repository import KnowledgeEmbeddingBindingRepository
from backend.services.knowledge_service.repositories.knowledge_workspace_repository import (
    KnowledgeWorkspaceRepository,
    translate_name_conflict,
)
from backend.services.knowledge_service.retrieval import validate_retrieval
from backend.services.knowledge_service.schemas import KnowledgeBaseUpdate, KnowledgeFileUpdate, KnowledgeFolderCreate, KnowledgeSettings
from backend.services.knowledge_service.tasks import guard_manual_operation
from backend.services.model_service import get_enabled_model


def folder_data(row):
    return {"folder_id": row.folder_id, "parent_id": row.parent_id, "name": row.name}


async def get_settings(db, uid, kb_id):
    base = await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id)
    binding = await KnowledgeEmbeddingBindingRepository(db).get(uid=uid, kb_id=kb_id)
    locked = binding.embedding_model_spec if binding else base.settings.get("_locked_model")
    embedding_available = None
    if locked:
        try:
            await get_enabled_model(db, locked, category="embedding")
        except (ValueError, LookupError):
            embedding_available = False
        else:
            embedding_available = True
    capabilities = None
    if binding:
        try:
            capabilities = await KnowledgeFactory.create("milvus").capabilities(binding.collection_name)
        except Exception:
            # 存储暂时离线时仍允许用户读取和修改配置。查询时另行强校验。
            logger.warning("无法读取知识库集合能力 kb_id=%s", kb_id, exc_info=True)
    return {
        "kb_id": kb_id,
        "settings_revision": base.settings.get("_revision", 0),
        "capabilities": capabilities,
        "embedding_available": embedding_available,
        "name": base.name,
        "description": base.description,
        "status": base.status,
        "settings": KnowledgeSettings.model_validate(base.settings).model_dump(),
        "embedding_model_spec": locked,
    }


async def update_settings(db, uid, kb_id, payload: KnowledgeBaseUpdate):
    base = await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id, lock=True)
    binding = await KnowledgeEmbeddingBindingRepository(db).get(uid=uid, kb_id=kb_id)
    revision = base.settings.get("_revision", 0)
    if payload.settings_revision is not None and payload.settings_revision != revision:
        raise KnowledgeConflict("知识库配置已更新，请重新打开配置后再保存")
    merged = {**base.settings, **payload.settings.model_dump(exclude_unset=True)}
    settings = KnowledgeSettings.model_validate(merged)
    validate_retrieval(settings)
    if settings.kb_type != base.settings.get("kb_type", "milvus"):
        raise ValueError("知识库类型不可修改")
    locked = binding.embedding_model_spec if binding else base.settings.get("_locked_model")
    requested = settings.embedding_model_spec
    if locked and requested and requested != locked:
        raise ValueError("已绑定的知识库不能更换 Embedding 模型")
    if requested and not locked:
        await get_enabled_model(db, requested, category="embedding")
    base.name, base.description = payload.name, payload.description.strip()
    base.settings = {**merged, "embedding_model_spec": locked or requested, "_revision": revision + 1}
    async with translate_name_conflict(db):
        await db.commit()
    return await get_settings(db, uid, kb_id)


async def list_folders(db, uid, kb_id):
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id)
    return [folder_data(row) for row in await repo.folders(kb_id)]


async def save_folder(db, uid, kb_id, payload: KnowledgeFolderCreate, folder_id=None):
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id, lock=True)
    await repo.folder(kb_id, payload.parent_id)
    folders = await repo.folders(kb_id)
    if (await repo.require_base(uid, kb_id)).settings.get("kb_type", "milvus") != "milvus":
        raise ValueError("外部知识库不支持目录")
    name = await repo.available_name(kb_id, payload.parent_id, payload.name, excluding=folder_id)
    row = await repo.folder(kb_id, folder_id)
    if row:
        parent = payload.parent_id
        by_id = {item.folder_id: item for item in folders}
        while parent:
            if parent == folder_id:
                raise ValueError("不能将文件夹移动到自身或子目录")
            parent = by_id[parent].parent_id
        row.name, row.parent_id = name, payload.parent_id
    else:
        row = KnowledgeFolder(folder_id=uuid4().hex, kb_id=kb_id, name=name, parent_id=payload.parent_id)
        db.add(row)
    async with translate_name_conflict(db):
        await db.commit()
    return folder_data(row)


async def delete_folder(db, uid, kb_id, folder_id):
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id, lock=True)
    row = await repo.folder(kb_id, folder_id)
    if any(item.parent_id == folder_id for item in await repo.folders(kb_id)) or await repo.folder_has_files(
        kb_id, folder_id
    ):
        raise ValueError("请先移走或删除文件夹中的内容")
    await db.delete(row)
    async with translate_name_conflict(db):
        await db.commit()
    return {"folder_id": folder_id}


async def update_file(db, uid, kb_id, file_id, payload: KnowledgeFileUpdate):
    repo = KnowledgeWorkspaceRepository(db)
    await guard_manual_operation(db, uid, kb_id, file_id)
    await repo.folder(kb_id, payload.folder_id)
    row = (await repo.files(kb_id, [file_id], lock=True))[0]
    if row.status in {"parsing", "indexing", "extracting"}:
        raise ValueError("文件正在处理中")
    # 对象键和索引 ID 保持稳定；展示名称由 PostgreSQL 元数据拥有。
    name = await repo.available_name(kb_id, payload.folder_id, payload.name, excluding=file_id)
    row.original_file_name, row.folder_id = name, payload.folder_id
    async with translate_name_conflict(db):
        await db.commit()
    return {"file_id": file_id}
