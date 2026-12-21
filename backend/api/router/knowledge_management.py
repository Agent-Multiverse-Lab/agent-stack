"""知识库管理、批量导入、目录、阅读与检索。"""

import asyncio
from typing import Literal, get_args
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from backend.api.entities.knowledge import KnowledgeMarkdownUpdate, KnowledgeRevision
from backend.api.entities.knowledge_workspace import KnowledgeFileUpdate, KnowledgeFolderCreate, Processing
from backend.api.router.knowledge_access import Database, KnowledgeRoute, Manage, Read, require_admin
from backend.database.models import KnowledgeFile, KnowledgeFolder
from backend.database.repositories.knowledge_workspace_repository import KnowledgeWorkspaceRepository
from backend.knowledge import documents, imports
from backend.knowledge.access import authorize
from backend.knowledge.chunking.presets import get_chunk_preset_options
from backend.knowledge.connectors import CONNECTORS, connection
from backend.knowledge.flow.parser import Parser
from backend.knowledge.url_fetcher import fetch_url_content
from backend.service import knowledge_catalog as catalog
from backend.service import knowledge_service as service
from backend.service import knowledge_workspace_service as workspace
from backend.service import task_service
from backend.utils.auth import AuthenticatedUser

router = APIRouter(dependencies=[Depends(require_admin)], route_class=KnowledgeRoute)
KB = "/knowledge-bases/{kb_id}"
DOCS = KB + "/documents"


@router.get("/types")
async def types(user: AuthenticatedUser):
    kb_types = {}
    for kind in get_args(catalog.CreatableKnowledgeType):
        if kind == "milvus":
            kb_types[kind] = {"supports_documents": True, "supports_document_read": True}
            continue
        provider = CONNECTORS[kind]
        kb_types[kind] = {
            "name": provider.name,
            "supports_documents": False,
            "supports_document_read": provider.supports_document_read,
            "create_params": provider.get_create_params_config(),
            "query_params": provider.get_query_params_config(),
        }
    return {"message": "success", "kb_types": kb_types}


@router.get("/chunk-presets")
async def presets(user: AuthenticatedUser):
    return {"chunk_presets": get_chunk_preset_options(), "message": "success"}


@router.get("/files/supported-types")
async def supported(user: AuthenticatedUser):
    from backend.knowledge.parsing import SUPPORTED_FILE_EXTENSIONS

    return {"message": "success", "file_types": sorted(set(Parser().supported_types()) | set(SUPPORTED_FILE_EXTENSIONS)), "max_size": imports.MAX_UPLOAD}


@router.get("/stats")
async def stats(user: AuthenticatedUser, db: Database):
    return await catalog.stats(db, user.uid)


member_router = APIRouter(route_class=KnowledgeRoute)


@member_router.get("/knowledge-bases/accessible")
async def accessible(user: AuthenticatedUser, db: Database):
    fields = {"name", "kb_id", "description", "created_by", "kb_type", "supports_documents", "supports_document_read"}
    rows = await catalog.accessible(db, user.uid)
    return {"knowledge_bases": [{k: v for k, v in row.items() if k in fields} for row in rows]}


@router.get("/knowledge-bases")
async def available(user: AuthenticatedUser, db: Database):
    return {"knowledge_bases": await catalog.accessible(db, user.uid)}


@router.post("/knowledge-bases")
async def create(payload: catalog.CreateBase, user: AuthenticatedUser, db: Database):
    return await catalog.create(db, user.uid, payload)


@router.get(KB)
async def detail(scope: Read, db: Database, include_files: bool = False):
    base, _, level = scope
    result = catalog.summary(base, level)
    await catalog.attach_stats(db, [result])
    result["sample_questions"] = base.settings.get("_questions", [])
    if include_files:
        result["files"] = {row.file_id: metadata(row) for row in await service.list_files(db, uid=base.uid, kb_id=base.kb_id)}
    return result


@router.put(KB)
async def update(scope: Manage, payload: catalog.BaseInput, db: Database):
    return {"knowledge_base": await catalog.update(db, scope, payload)}


@router.delete(KB)
async def remove(scope: Manage, db: Database):
    return await service.delete_knowledge_base(db, uid=scope[0].uid, kb_id=scope[0].kb_id)


@router.get(KB + "/export", status_code=501)
async def export_status(scope: Read):
    """正式版保留的未开放操作。保持与 v0.8.0 一致的权限检查和 HTTP 状态。"""
    raise HTTPException(501, "知识库导出暂不支持")


@router.post("/files/upload")
async def upload(file: UploadFile, user: AuthenticatedUser, db: Database, kb_id: str | None = None):
    return await imports.stage(db, user.uid, kb_id, file.filename, await file.read(imports.MAX_UPLOAD + 1), file.content_type)


@router.post("/files/fetch-url")
async def fetch(db: Database, user: AuthenticatedUser, kb_id: str | None = Body(None), url: str = Body()):
    if kb_id is not None:
        base, _, _ = await authorize(db, user.uid, kb_id, manage=True)
        imports.require_documents(base)
    content, final = await fetch_url_content(url)
    from uuid import uuid4

    return {**await imports.stage(db, user.uid, kb_id, uuid4().hex + ".html", content, "text/html"), "url": final, "final_url": final, "status": "success"}


@router.post("/files/import-workspace")
async def import_workspace(db: Database, user: AuthenticatedUser, kb_id: str = Body(), thread_id: str = Body(), paths: list[str] = Body(min_length=1, max_length=100)):
    from backend.service.sandbox_service import download_workspace_file

    base, _, _ = await authorize(db, user.uid, kb_id, manage=True)
    imports.require_documents(base)
    result = []
    for path in paths:
        content, name = await download_workspace_file(db, uid=user.uid, thread_id=thread_id, path=path)
        result.append({**await imports.stage(db, user.uid, kb_id, name, content), "workspace_path": path})
    return {"items": result}


@router.post(DOCS)
async def process(kb_id: str, user: AuthenticatedUser, db: Database, payload: imports.Manifest):
    return await imports.register(db, user.uid, kb_id, payload, True)


@router.post(DOCS + "/add")
async def add(kb_id: str, user: AuthenticatedUser, db: Database, payload: imports.Manifest):
    return await imports.register(db, user.uid, kb_id, payload, False)


def metadata(file):
    return {
        "file_id": file.file_id,
        "filename": file.original_file_name,
        "parent_id": file.folder_id,
        "status": file.status,
        "size": file.file_size,
        "content_hash": file.content_hash,
        "revision": file.markdown_revision,
        "generation": file.index_generation,
        "updated_at": file.updated_at,
        "created_at": file.created_at,
        "processing_params": {k: v for k, v in file.processing_params.items() if not k.startswith("_")},
    }


@router.get(DOCS + "/search")
async def search_documents(scope: Read, db: Database, query: str = "", offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
    base = scope[0]
    imports.require_documents(base)
    query = query.strip()
    rows = []
    total = 0
    if query:
        statement = select(KnowledgeFile).where(KnowledgeFile.kb_id == base.kb_id, KnowledgeFile.original_file_name.icontains(query, autoescape=True))
        total = await db.scalar(select(func.count()).select_from(statement.subquery()))
        rows = [metadata(f) for f in await db.scalars(statement.order_by(KnowledgeFile.original_file_name, KnowledgeFile.file_id).offset(offset).limit(limit))]
    return {"files": rows, "total": total, "offset": offset, "limit": limit, "has_more": offset + limit < total}


@router.get(DOCS)
async def listing(
    scope: Read,
    db: Database,
    parent_id: str | None = None,
    keyword: str = "",
    status: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    page: int = Query(1, ge=1),
    page_size: int | None = Query(None, ge=1, le=500),
    recursive: bool = False,
    sort_by: Literal["filename", "content_amount", "status", "created_at"] = "filename",
    sort_order: Literal["ascend", "descend"] = "ascend",
    search_text: str | None = Query(None, alias="query"),
):
    base = scope[0]
    imports.require_documents(base)
    repo = KnowledgeWorkspaceRepository(db)
    await repo.folder(base.kb_id, parent_id)
    limit = page_size or limit
    offset = offset + (page - 1) * limit
    query = select(KnowledgeFile).where(KnowledgeFile.kb_id == base.kb_id)
    if status and status != "all":
        query = query.where(KnowledgeFile.status == status)
    tree = await repo.folders(base.kb_id)
    keyword = (search_text if search_text is not None else keyword).strip()
    if keyword:
        query = query.where(KnowledgeFile.original_file_name.icontains(keyword, autoescape=True))
    elif search_text is not None:
        return {"files": [], "total": 0, "has_more": False}
    elif not recursive:
        query = query.where(KnowledgeFile.folder_id == parent_id)
    elif parent_id:
        descendants = {parent_id}
        while children := {row.folder_id for row in tree if row.parent_id in descendants} - descendants:
            descendants.update(children)
        query = query.where(KnowledgeFile.folder_id.in_(descendants))
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    order = {"filename": KnowledgeFile.original_file_name, "content_amount": KnowledgeFile.file_size, "status": KnowledgeFile.status, "created_at": KnowledgeFile.created_at}[sort_by]
    rows = await db.scalars(query.order_by(order.desc() if sort_order == "descend" else order, KnowledgeFile.file_id).offset(offset).limit(limit))
    folders = [workspace.folder_data(row) for row in tree if row.parent_id == parent_id]
    return {"files": [metadata(row) for row in rows], "folders": folders, "total": total, "offset": offset, "page": page, "limit": limit, "page_size": limit, "has_more": offset + limit < total}


@router.get(DOCS + "/exists")
async def exists(scope: Read, db: Database, content_hash: str | None = None, filename: str | None = None):
    base = scope[0]
    if filename:
        parts = imports.source_segments(filename)
        folders, files = await imports.siblings(db, base.kb_id)
        parent = None
        for part in parts[:-1]:
            parent = folders.get((parent, imports.name_key(part)))
            if not parent:
                return {"exists": False}
        return {"exists": (parent, imports.name_key(parts[-1])) in files}
    if not content_hash:
        raise ValueError("请指定文件名或摘要")
    ids = await db.scalars(select(KnowledgeFile.file_id).where(KnowledgeFile.kb_id == base.kb_id, KnowledgeFile.content_hash == content_hash))
    files = list(ids)
    return {"exists": bool(files), "file_ids": files}


@router.post(KB + "/folders")
async def folder(scope: Manage, db: Database, payload: KnowledgeFolderCreate):
    base = scope[0]
    imports.require_documents(base)
    return await workspace.save_folder(db, base.uid, base.kb_id, payload)


@router.put(KB + "/folders/{folder_id}/rename")
async def rename(scope: Manage, db: Database, folder_id: str, payload: KnowledgeFolderCreate):
    base = scope[0]
    row = await KnowledgeWorkspaceRepository(db).folder(base.kb_id, folder_id)
    if "parent_id" not in payload.model_fields_set:
        payload.parent_id = row.parent_id
    return await workspace.save_folder(db, base.uid, base.kb_id, payload, folder_id)


@router.delete(KB + "/folders/{folder_id}")
async def remove_folder(scope: Manage, db: Database, folder_id: str):
    base = scope[0]
    await KnowledgeWorkspaceRepository(db).folder(base.kb_id, folder_id)
    return await service.delete_node(db, base, folder_id)


class MoveDocument(BaseModel):
    new_parent_id: str | None


@router.put(DOCS + "/{doc_id}/move")
async def move(scope: Manage, db: Database, doc_id: str, payload: MoveDocument):
    new_parent_id = payload.new_parent_id
    base = scope[0]
    folder = await db.scalar(select(KnowledgeFolder).where(KnowledgeFolder.kb_id == base.kb_id, KnowledgeFolder.folder_id == doc_id))
    if folder:
        return await workspace.save_folder(db, base.uid, base.kb_id, KnowledgeFolderCreate(name=folder.name, parent_id=new_parent_id), doc_id)
    row = (await KnowledgeWorkspaceRepository(db).files(base.kb_id, [doc_id]))[0]
    return await workspace.update_file(db, base.uid, base.kb_id, doc_id, KnowledgeFileUpdate(name=row.original_file_name, folder_id=new_parent_id))


class Action(BaseModel):
    file_ids: list[str] = Field(default_factory=list, max_length=1000)
    params: Processing | None = None


@router.delete(DOCS + "/batch")
async def delete_batch(scope: Manage, db: Database, file_ids: list[str] = Body(min_length=1, max_length=1000)):
    base, actor, _ = scope
    kb_id = base.kb_id
    imports.require_documents(base)
    failed = []
    for doc_id in file_ids:
        base, _, _ = await authorize(db, actor.uid, kb_id, manage=True, lock=True)
        try:
            await service.delete_node(db, base, doc_id)
        except (LookupError, ValueError) as exc:
            await db.rollback()
            failed.append({"doc_id": doc_id, "error": str(exc)})
    if len(failed) == len(file_ids):
        raise ValueError("没有删除任何文档")
    return {"deleted_count": len(file_ids) - len(failed), "failed_items": failed}


@router.delete(DOCS + "/{doc_id}")
async def delete(scope: Manage, db: Database, doc_id: str):
    base = scope[0]
    imports.require_documents(base)
    return await service.delete_node(db, base, doc_id)


@router.post(DOCS + "/parse", status_code=202)
async def parse_documents(scope: Manage, db: Database, payload: Action | list[str]):
    return await submit(scope, db, "parse", payload)


@router.post(DOCS + "/parse-pending", status_code=202)
async def parse_pending(scope: Manage, db: Database, payload: Action | None = None):
    return await submit(scope, db, "parse-pending", payload)


@router.post(DOCS + "/index", status_code=202)
async def index_documents(scope: Manage, db: Database, payload: Action | list[str]):
    return await submit(scope, db, "index", payload)


@router.post(DOCS + "/index-pending", status_code=202)
async def index_pending(scope: Manage, db: Database, payload: Action | None = None):
    return await submit(scope, db, "index-pending", payload)


async def submit(scope, db, action, payload):
    base = scope[0]
    data = Action(file_ids=payload) if isinstance(payload, list) else (payload or Action())
    pending = action.endswith("-pending")
    if pending and data.file_ids:
        raise ValueError("待处理批次按状态选取，不能指定文件")
    task = await task_service.create_task(db, base.uid, base.kb_id, action.removesuffix("-pending"), data.model_dump(exclude_unset=True, exclude_none=True), all_pending=pending)
    return {**task, "job_id": task["task_id"]}


async def base_job(db, base, job_id, *, lock=False):
    from backend.database.models import KnowledgeTask

    query = select(KnowledgeTask).where(KnowledgeTask.task_id == job_id, KnowledgeTask.kb_id == base.kb_id)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise LookupError("任务不存在")
    return row


@router.get(KB + "/jobs")
async def jobs(scope: Manage, db: Database):
    base = scope[0]
    rows = await KnowledgeWorkspaceRepository(db).tasks(base.uid, base.kb_id)
    return [task_service.task_data(row) for row in rows]


@router.get(KB + "/jobs/{job_id}")
async def job(scope: Manage, db: Database, job_id: str):
    return task_service.task_data(await base_job(db, scope[0], job_id))


@router.post(KB + "/jobs/{job_id}/cancel")
async def cancel_job(scope: Manage, db: Database, job_id: str):
    return await task_service.cancel_locked(db, await base_job(db, scope[0], job_id, lock=True))


@router.post(KB + "/jobs/{job_id}/retry", status_code=202)
async def retry_job(scope: Manage, db: Database, job_id: str):
    row = await base_job(db, scope[0], job_id, lock=True)
    result = await task_service.retry_authorized_parse(db, row)
    return {**result, "job_id": result["task_id"]}


class Reset(BaseModel):
    expected_revision: int | None = Field(None, ge=0)
    params: Processing = Field(default_factory=Processing)


class Edit(KnowledgeRevision):
    content: str = Field(min_length=1, max_length=10_000_000)


async def reset_job(db, base, doc_id, payload):
    task = await task_service.create_task(db, base.uid, base.kb_id, "parse", {"file_ids": [doc_id], **payload})
    return {**task, "job_id": task["task_id"]}


@router.post(DOCS + "/{doc_id}/reparse", status_code=202)
async def reparse(scope: Manage, db: Database, doc_id: str, payload: Reset | None = None):
    base = scope[0]
    row = (await KnowledgeWorkspaceRepository(db).files(base.kb_id, [doc_id]))[0]
    data = (payload or Reset()).model_dump(exclude_unset=True, exclude_none=True)
    data.setdefault("expected_revision", row.markdown_revision)
    return await reset_job(db, base, doc_id, data)


@router.post(DOCS + "/{doc_id}/markdown")
async def edit(scope: Manage, db: Database, doc_id: str, payload: Edit | KnowledgeMarkdownUpdate, response: Response):
    base = scope[0]
    if isinstance(payload, Edit):
        if not payload.content.strip():
            raise ValueError("正文不能为空")
        response.status_code = 202
        return await reset_job(db, base, doc_id, {**payload.model_dump(), "params": {"auto_index": False}})
    return await service.save_markdown(db, uid=base.uid, kb_id=base.kb_id, file_id=doc_id, **payload.model_dump())


@router.get(DOCS + "/{doc_id}/download")
async def download(scope: Read, db: Database, doc_id: str, variant: Literal["original", "markdown"] = "original"):
    base = scope[0]
    if variant == "markdown":
        doc = await service.get_file_markdown(db, uid=base.uid, kb_id=base.kb_id, file_id=doc_id)
        data = doc["markdown"].encode()
        name = doc["file_name"] + ".md"
    else:
        name, _, data = await service.download_file(db, uid=base.uid, kb_id=base.kb_id, file_id=doc_id)
    return Response(data, media_type="application/octet-stream", headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe="")})


@router.get(DOCS + "/{doc_id}/basic")
async def basic(scope: Read, db: Database, doc_id: str):
    return {"meta": metadata((await KnowledgeWorkspaceRepository(db).files(scope[0].kb_id, [doc_id]))[0])}


@router.get(DOCS + "/{doc_id}/markdown")
async def markdown(scope: Manage, db: Database, doc_id: str):
    return await service.get_file_markdown(db, uid=scope[0].uid, kb_id=scope[0].kb_id, file_id=doc_id)


@router.get(DOCS + "/{doc_id}")
@router.get(DOCS + "/{doc_id}/content")
async def content(scope: Read, db: Database, doc_id: str, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
    base = scope[0]
    meta = await basic(scope, db, doc_id)
    result = await service.list_file_chunks(db, uid=base.uid, kb_id=base.kb_id, file_id=doc_id, offset=offset, limit=limit)
    lines = [
        {"id": c["chunk_id"], "content": c["content"], "chunk_order_index": c["chunk_index"], **c["source"], "graph_indexed": meta["meta"]["status"] == "extracted", "extraction_result": c.get("extraction_result")} for c in result["chunks"]
    ]
    location = {"available": False, "reason": "content_unavailable"}
    markdown = None
    if meta["meta"]["revision"]:
        try:
            parsed = await service.get_file_markdown(db, uid=base.uid, kb_id=base.kb_id, file_id=doc_id)
        except (ValueError, LookupError):
            pass
        else:
            markdown = parsed["markdown"]
            if meta["meta"]["generation"] != parsed["generation"] or meta["meta"]["revision"] != parsed["revision"]:
                location["reason"] = "index_changed"
            elif meta["meta"]["status"] not in {"indexed", "extracted", "extracting"}:
                location["reason"] = "document_not_indexed"
            elif all(line["start_line"] for line in lines):
                location = {"available": True, "reason": None}
            else:
                location["reason"] = "location_unavailable"
    return {**meta, **result, "content": markdown, "lines": lines, "line_location": location}


@router.get(DOCS + "/{doc_id}/open")
async def read_lines(scope: Read, db: Database, doc_id: str, offset: int = 0, limit: int = 800, revision: int | None = None, generation: str | None = None):
    base = scope[0]
    if base.settings.get("kb_type") == "feishu":
        provider, config = connection(base)
        return await provider.open_document(base.kb_id, doc_id, config=config, offset=offset, limit=limit)
    doc = await service.get_file_markdown(db, uid=base.uid, kb_id=base.kb_id, file_id=doc_id)
    if (revision is not None and doc["revision"] != revision) or (generation and doc["generation"] != generation):
        from backend.exception.knowledge_exception import KnowledgeConflict

        raise KnowledgeConflict("文档已更新，请重新检索")
    return {**documents.build_open_file_window(doc.pop("markdown"), offset=offset, limit=limit), **doc}


@router.post(DOCS + "/{doc_id}/find")
async def find(
    scope: Read,
    db: Database,
    doc_id: str,
    patterns: list[str] = Body(min_length=1, max_length=20),
    use_regex: bool = Body(False),
    case_sensitive: bool = Body(False),
    max_windows: int = Body(5, ge=1, le=20),
    window_size: int = Body(80, ge=1, le=200),
):
    base = scope[0]
    doc = await service.get_file_markdown(db, uid=base.uid, kb_id=base.kb_id, file_id=doc_id)
    try:
        return await asyncio.to_thread(documents.build_find_file_windows, doc["markdown"], patterns=patterns, use_regex=use_regex, case_sensitive=case_sensitive, max_windows=max_windows, window_size=window_size)
    except TimeoutError as exc:
        raise ValueError("表达式匹配超时") from exc


@router.post(KB + "/query-test")
async def query_test(scope: Read, db: Database, query: str = Body(min_length=1, max_length=2000), meta: dict = Body(default_factory=dict)):
    return await catalog.query(db, scope[0], query, meta)


@router.post(KB + "/query")
async def query(scope: Read, db: Database, query: str = Body(min_length=1, max_length=2000), meta: dict = Body(default_factory=dict)):
    return {"status": "success", "result": await catalog.query(db, scope[0], query, meta)}


@router.get(KB + "/query-params")
async def get_query(scope: Read, db: Database):
    return {"message": "success", "params": await catalog.query_config(db, scope[0])}


@router.put(KB + "/query-params")
async def save_query(scope: Manage, db: Database, params: dict):
    return await catalog.save_query(db, scope[0], params)


@router.get(KB + "/sample-questions")
async def questions(scope: Read):
    base = scope[0]
    values = base.settings.get("_questions", [])
    return {"message": "success", "questions": values, "count": len(values), "kb_id": base.kb_id}


@router.post(KB + "/sample-questions")
async def generate_questions(scope: Manage, db: Database, count: int = Body(10, embed=True, ge=1, le=100)):
    from backend.knowledge.evaluation.jobs import model
    from backend.knowledge.questions import build_sample_questions_user_message, parse_sample_questions_content

    base, actor, _ = scope
    imports.require_documents(base)
    files = [{"filename": file.original_file_name, "type": file.content_type} for file in await service.list_files(db, uid=base.uid, kb_id=base.kb_id)]
    if not files:
        raise ValueError("请先添加文件")
    llm = await model(db, base.settings.get("llm_model_spec"))
    message = build_sample_questions_user_message(base.name, files, count)
    await db.commit()
    result = await llm.ainvoke(message + '只返回 JSON 对象，格式为 {"questions":["问题"]}。')
    values = parse_sample_questions_content(result.content)
    if not all(isinstance(q, str) and q.strip() for q in values):
        raise ValueError("问题必须是非空文本")
    scope = await authorize(db, actor.uid, base.kb_id, manage=True, lock=True)
    base = scope[0]
    base.settings = {**base.settings, "_questions": values[:count]}
    await db.commit()
    return await questions(scope)


@router.post("/generate-description")
async def description(user: AuthenticatedUser, db: Database, name: str = Body(min_length=1, max_length=255), current_description: str = Body("", max_length=10000), file_list: list[str] = Body(default_factory=list, max_length=100)):
    from backend.knowledge.access import principal
    from backend.knowledge.evaluation.jobs import model

    actor = await principal(db, user.uid)
    if actor.role not in {"admin", "superadmin"}:
        raise PermissionError("需要知识库管理员角色")
    llm = await model(db, None)
    response = await llm.ainvoke(f"根据以下名称、描述和文件名生成简洁的中文知识库描述，说明适合查询的主题。只返回描述。\n{name}\n{current_description}\n{file_list[:20]}")
    return {"description": response.content, "status": "success"}


@router.get("/ocr/options")
async def ocr_options(user: AuthenticatedUser):
    from backend.knowledge.parsing.engines import ENGINE_SPECS

    return {key: {"name": spec.display_name, "extensions": sorted(spec.supported_extensions)} for key, spec in ENGINE_SPECS.items()}


@router.get("/ocr/health")
async def ocr_health(user: AuthenticatedUser, db: Database):
    from backend.knowledge.access import principal
    from backend.knowledge.parsing.hosted import health

    if (await principal(db, user.uid)).role not in {"admin", "superadmin"}:
        raise PermissionError("需要知识库管理员角色")
    return await health()


@router.get(KB + "/images/{object_path:path}")
async def image(scope: Read, db: Database, object_path: str):
    from backend.knowledge.parsing.hosted import asset_prefix

    file_id, _, token = object_path.partition("/")
    if not file_id or not token or "/" in token:
        raise LookupError("图片不存在")

    base = scope[0]
    file = (await KnowledgeWorkspaceRepository(db).files(base.kb_id, [file_id]))[0]
    assets = file.processing_params.get("_assets", {})
    if token not in assets.get("tokens", []):
        raise LookupError("图片不存在或修订已过期")
    name = asset_prefix(base.uid, base.kb_id, file_id, assets["group"]) + token
    data = await service.get_storage().adownload_file(service._KNOWLEDGE_BUCKET, name)
    from io import BytesIO

    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as img:
            kind = img.get_format_mimetype()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("图片格式无效") from exc
    return Response(data, media_type=kind, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


@router.get(DOCS + "/{doc_id}/preview")
async def preview(scope: Read, db: Database, doc_id: str):
    from backend.knowledge.parsing.file_preview import prepare_file_preview, preview_too_large
    from backend.knowledge.parsing.media import MAX_FILE_PREVIEW_BYTES
    from backend.knowledge.parsing.office_conversion import OfficeConversionError, convert_office_to_pdf, is_office_pdf_convertible

    base = scope[0]
    repo = KnowledgeWorkspaceRepository(db)
    file = (await repo.files(base.kb_id, [doc_id]))[0]
    if file.file_size > MAX_FILE_PREVIEW_BYTES:
        return preview_too_large().payload()
    storage = service.get_storage()
    name = file.processing_params.get("original_filename", file.original_file_name)
    bucket = service._KNOWLEDGE_BUCKET
    if is_office_pdf_convertible(name):
        cache = f"knowledge-files/{base.uid}/{base.kb_id}/{doc_id}/preview.pdf"
        from minio.error import S3Error

        try:
            cached = await asyncio.to_thread(storage.check_file_exist, bucket, cache)
        except S3Error as exc:
            if exc.code not in {"NoSuchKey", "NoSuchObject", "NotFound"}:
                raise
            cached = False
        if cached:
            data = await storage.adownload_file(bucket, cache)
        else:
            raw = await storage.adownload_file(bucket, file.original_object_name)
            try:
                data = await convert_office_to_pdf(name, raw)
            except OfficeConversionError as exc:
                raise ValueError("Office PDF 转换失败，请检查文件与 LibreOffice 配置") from exc
            await repo.files(base.kb_id, [doc_id], lock=True)
            await storage.aupload_file(bucket, cache, data, "application/pdf")
            await db.commit()
        name = "preview.pdf"
    else:
        data = await storage.adownload_file(bucket, file.original_object_name)
    prepared = prepare_file_preview(name, data)
    if isinstance(prepared.content, bytes):
        return Response(prepared.content, media_type=prepared.media_type, headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox", "Cache-Control": "private, no-store"})
    return prepared.payload()
