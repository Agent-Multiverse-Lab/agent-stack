"""知识库工作区的配置和目录。"""

from uuid import uuid4

from backend.api.entities.knowledge_workspace import KnowledgeSettings
from backend.database.models import KnowledgeFolder
from backend.database.repositories.knowledge_repository import KnowledgeEmbeddingBindingRepository
from backend.database.repositories.knowledge_workspace_repository import (
    KnowledgeWorkspaceRepository,
    translate_name_conflict,
)
from backend.exception.knowledge_exception import KnowledgeConflict
from backend.model import get_enabled_model
from backend.service.task_service import guard_manual_operation


def folder_data(row):
    return {"folder_id": row.folder_id, "parent_id": row.parent_id, "name": row.name}


async def get_settings(db, uid, kb_id):
    base = await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id)
    binding = await KnowledgeEmbeddingBindingRepository(db).get(uid=uid, kb_id=kb_id)
    return {
        "kb_id": kb_id,
        "name": base.name,
        "description": base.description,
        "status": base.status,
        "settings": KnowledgeSettings.model_validate(base.settings).model_dump(),
        "embedding_model_spec": binding.embedding_model_spec if binding else None,
    }


async def update_settings(db, uid, kb_id, payload):
    base = await KnowledgeWorkspaceRepository(db).require_base(uid, kb_id, lock=True)
    binding = await KnowledgeEmbeddingBindingRepository(db).get(uid=uid, kb_id=kb_id)
    requested = payload.settings.embedding_model_spec
    if binding and requested and requested != binding.embedding_model_spec:
        raise ValueError("已建立索引的知识库不能更换 Embedding 模型")
    if requested:
        await get_enabled_model(db, requested, category="embedding")
    base.name, base.description = payload.name, payload.description.strip()
    base.settings = payload.settings.model_dump()
    async with translate_name_conflict(db):
        await db.commit()
    return await get_settings(db, uid, kb_id)


async def list_folders(db, uid, kb_id):
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id)
    return [folder_data(row) for row in await repo.folders(kb_id)]


async def save_folder(db, uid, kb_id, payload, folder_id=None):
    repo = KnowledgeWorkspaceRepository(db)
    await repo.require_base(uid, kb_id, lock=True)
    await repo.folder(kb_id, payload.parent_id)
    folders = await repo.folders(kb_id)
    if any(
        row.name == payload.name and row.parent_id == payload.parent_id and row.folder_id != folder_id
        for row in folders
    ):
        raise KnowledgeConflict("此目录下已有同名文件夹")
    row = await repo.folder(kb_id, folder_id)
    if row:
        parent = payload.parent_id
        by_id = {item.folder_id: item for item in folders}
        while parent:
            if parent == folder_id:
                raise ValueError("不能将文件夹移动到自身或子目录")
            parent = by_id[parent].parent_id
        row.name, row.parent_id = payload.name, payload.parent_id
    else:
        row = KnowledgeFolder(folder_id=uuid4().hex, kb_id=kb_id, name=payload.name, parent_id=payload.parent_id)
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


async def update_file(db, uid, kb_id, file_id, payload):
    repo = KnowledgeWorkspaceRepository(db)
    await guard_manual_operation(db, uid, kb_id, file_id)
    await repo.folder(kb_id, payload.folder_id)
    row = (await repo.files(kb_id, [file_id], lock=True))[0]
    if row.status in {"parsing", "indexing", "extracting"}:
        raise ValueError("文件正在处理中")
    # 对象键和索引 ID 保持稳定；展示名称由 PostgreSQL 元数据拥有。
    row.original_file_name, row.folder_id = payload.name, payload.folder_id
    async with translate_name_conflict(db):
        await db.commit()
    return {"file_id": file_id}
