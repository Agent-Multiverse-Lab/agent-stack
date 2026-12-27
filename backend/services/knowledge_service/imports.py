"""按操作者绑定暂存件。登记时提升已有对象的归属，不复制或接受任意对象路径。"""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from backend.infrastructure.database.models import KnowledgeFile, KnowledgeFolder, KnowledgeImport, KnowledgeStage, User
from backend.services.knowledge_service import operations as service
from backend.services.knowledge_service.access import authorize, principal
from backend.services.knowledge_service.chunking.presets import resolve_chunk_processing_params
from backend.services.knowledge_service.errors import KnowledgeConflict
from backend.services.knowledge_service.flow.parser import Parser
from backend.services.knowledge_service.names import name_key, normalize_name, source_segments, suffixed_name
from backend.services.knowledge_service.parsing import is_supported_file_extension
from backend.services.knowledge_service.repositories.knowledge_cleanup_repository import enqueue_cleanup
from backend.services.knowledge_service.repositories.knowledge_workspace_repository import KnowledgeWorkspaceRepository
from backend.services.knowledge_service.schemas import Processing
from backend.services.knowledge_service.tasks import stage_task

MAX_UPLOAD = 100 * 1024 * 1024


class ImportParams(Processing):
    content_type: Literal["file"] = "file"
    parent_id: str | None = None
    source_paths: dict[str, str] = Field(default_factory=dict)
    source_path: str | None = None


class Manifest(BaseModel):
    items: list[str] = Field(min_length=1, max_length=500)
    params: ImportParams = Field(default_factory=ImportParams)
    import_id: str | None = Field(default=None, min_length=1, max_length=128)


def require_documents(base):
    if base.settings.get("kb_type", "milvus") != "milvus":
        raise ValueError("外部知识库只支持读取")


async def stage(db, uid, kb_id, filename, data, content_type=None):
    if kb_id is None:
        if (await principal(db, uid)).role not in {"admin", "superadmin"}:
            raise PermissionError("需要管理员权限")
        prefix = f"knowledge-staged/{uid}"
    else:
        base, _, _ = await authorize(db, uid, kb_id, manage=True)
        require_documents(base)
        prefix = f"knowledge-files/{base.uid}/{kb_id}"
    filename = normalize_name(filename)
    if not (Parser().supports(filename) or is_supported_file_extension(filename)) or not 0 < len(data) <= MAX_UPLOAD:
        raise ValueError("暂存文件类型不支持、内容为空或超过 100 MiB")
    stage_id = uuid4().hex
    name = f"{prefix}/{stage_id}/original/{service.sanitize_filename(filename)}"
    mime = (content_type or "application/octet-stream")[:128]
    digest = sha256(data).hexdigest()
    # 先登记延迟回收，覆盖服务在写对象后、记录暂存行前退出的窗口。
    guard = enqueue_cleanup(db, "object", name=name)
    guard.available_at = datetime.now(UTC) + timedelta(hours=1)
    await db.commit()
    await service.get_storage().aupload_file(service._KNOWLEDGE_BUCKET, name, data, mime)
    if kb_id is not None:
        await authorize(db, uid, kb_id, manage=True, lock=True)
    db.add(KnowledgeStage(stage_id=stage_id, kb_id=kb_id, uid=uid, filename=filename, object_name=name, content_type=mime, digest=digest, expires_at=datetime.now(UTC) + timedelta(days=7)))
    await db.delete(guard)
    await db.commit()
    return {"stage_id": stage_id, "minio_url": stage_id, "file_path": stage_id, "kb_id": kb_id, "original_filename": filename, "item": stage_id, "filename": filename, "size": len(data), "content_hash": digest}


async def expire_stage(db):
    row = await db.scalar(select(KnowledgeStage).where(KnowledgeStage.expires_at <= func.now()).limit(1).with_for_update(skip_locked=True))
    if row is None:
        return False
    enqueue_cleanup(db, "object", name=row.object_name)
    await db.delete(row)
    await db.commit()
    return True


def check_manifest(manifest, stages):
    sources = manifest.params.source_paths
    if set(sources) - set(stages):
        raise ValueError("清单中含有未暂存文件")
    paths = {}
    seen = set()
    for key in manifest.items:
        source = sources.get(key, manifest.params.source_path)
        parts = source_segments(source) if source is not None else [stages[key].filename]
        if source is not None:
            path = tuple(map(name_key, parts))
            if path in seen:
                raise ValueError("重复来源路径")
            seen.add(path)
        paths[key] = parts
    if any(path[:i] in seen for path in seen for i in range(1, len(path))):
        raise ValueError("文件同时被用作目录")
    return paths


async def siblings(db, kb_id):
    folders = {(row.parent_id, name_key(row.name)): row.folder_id for row in await KnowledgeWorkspaceRepository(db).folders(kb_id)}
    files = {(parent, name_key(name)) for parent, name in (await db.execute(select(KnowledgeFile.folder_id, KnowledgeFile.original_file_name).where(KnowledgeFile.kb_id == kb_id)))}
    return folders, files


async def register(db, uid, kb_id, manifest, process):
    base, _, _ = await authorize(db, uid, kb_id, manage=True)
    require_documents(base)
    items = manifest.items
    if len(set(items)) != len(items):
        raise ValueError("暂存对象不能重复")
    identity = manifest.import_id or sha256(json.dumps(items).encode()).hexdigest()
    params = manifest.params.model_dump(exclude_unset=True)
    fingerprint = sha256(json.dumps([kb_id, items, params, process], sort_keys=True).encode()).hexdigest()

    async def receipt():
        row = await db.get(KnowledgeImport, (uid, identity))
        if row and row.fingerprint != fingerprint:
            raise KnowledgeConflict("导入标识已用于不同请求")
        return row.response if row else None

    if prior := await receipt():
        return prior
    query = select(KnowledgeStage).where(KnowledgeStage.uid == uid, or_(KnowledgeStage.kb_id == kb_id, KnowledgeStage.kb_id.is_(None)), KnowledgeStage.stage_id.in_(items), KnowledgeStage.expires_at > func.now())
    stages = {row.stage_id: row for row in await db.scalars(query)}
    sizes = {}
    for key, row in stages.items():
        content = await service.get_storage().adownload_file(service._KNOWLEDGE_BUCKET, row.object_name)
        if sha256(content).hexdigest() != row.digest:
            raise KnowledgeConflict("暂存文件校验失败")
        sizes[key] = len(content)
        del content
    # 同一操作者跨库并发重放也串行；仅在登记阶段持锁。
    await db.scalar(select(User.uid).where(User.uid == uid).with_for_update())
    base, _, _ = await authorize(db, uid, kb_id, manage=True, lock=True)
    if prior := await receipt():
        return prior
    if len(stages) != len(items) or len(list(await db.scalars(query.with_for_update()))) != len(items):
        raise LookupError("暂存文件不存在、已领取或已过期")
    paths = check_manifest(manifest, stages)
    await KnowledgeWorkspaceRepository(db).folder(kb_id, manifest.params.parent_id)
    folders, files = await siblings(db, kb_id)
    added, failed = [], []
    for index, key in enumerate(items):
        row = stages[key]
        parent = manifest.params.parent_id
        parts = paths[key]
        entry = {"index": index, "item": key}
        pending = []
        try:
            for part in parts[:-1]:
                k = (parent, name_key(part))
                if k in files or len(part) > 255:
                    raise ValueError("目录名过长或已存在同名文件")
                if k not in folders:
                    folder = KnowledgeFolder(kb_id=kb_id, folder_id=uuid4().hex, parent_id=parent, name=part)
                    pending.append((k, folder))
                    parent = folder.folder_id
                else:
                    parent = folders[k]
            name = parts[-1]
            i = 1
            while (parent, name_key(name)) in files or (parent, name_key(name)) in folders:
                name = suffixed_name(parts[-1], i)
                i += 1
        except ValueError as exc:
            failed.append({**entry, "status": "failed", "error": str(exc)})
            continue
        for k, folder in pending:
            folders[k] = folder.folder_id
            db.add(folder)
            await db.flush()
        files.add((parent, name_key(name)))
        processing = {
            **Processing.model_validate(base.settings).model_dump(exclude_unset=True, exclude_none=True),
            **manifest.params.model_dump(include=set(Processing.model_fields), exclude_unset=True, exclude_none=True),
            **resolve_chunk_processing_params(base.settings, params),
            "parser_method": params.get("parser_method", base.settings.get("parser_method", "plain")),
            "original_filename": row.filename,
            "original_source_path": "/".join(parts),
        }
        db.add(
            KnowledgeFile(kb_id=kb_id, file_id=key, folder_id=parent, original_file_name=name, original_object_name=row.object_name, file_size=sizes[key], content_type=row.content_type, processing_params=processing, content_hash=row.digest)
        )
        await db.delete(row)
        added.append({**entry, "file_id": key, "status": "uploaded", "file_meta": {"filename": name, "parent_id": parent, "size": sizes[key], "content_hash": row.digest}})
    response = {"import_id": identity, "items": added, "failed_items": failed, "added": len(added), "failed": len(failed), "status": "success" if not failed else ("partial_failed" if added else "failed")}
    if process and added:
        names = {entry["file_id"]: entry["file_meta"]["filename"] for entry in added}
        task = stage_task(db, base.uid, kb_id, "parse", {"file_ids": list(names), "file_names": names, "operator_id": uid, "auto_index": params.get("auto_index", base.settings.get("auto_index", False))})
        response.update(status="queued", job_id=task.task_id, task_id=task.task_id)
    db.add(KnowledgeImport(kb_id=kb_id, uid=uid, import_id=identity, fingerprint=fingerprint, response=response))
    await db.commit()
    return response
