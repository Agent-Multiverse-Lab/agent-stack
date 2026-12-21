"""知识库向量记录 API。"""

from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Query,
    UploadFile,
)
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.entities.knowledge import (
    KnowledgeBaseCreateRequest,
    KnowledgeBaseDeleteResponse,
    KnowledgeBaseResponse,
    KnowledgeChatRequest,
    KnowledgeChatResponse,
    KnowledgeChunkSearchRequest,
    KnowledgeChunkSearchResponse,
    KnowledgeDeleteRequest,
    KnowledgeEntitySearchRequest,
    KnowledgeEntitySearchResponse,
    KnowledgeFileChunksResponse,
    KnowledgeFileDeleteResponse,
    KnowledgeFileMarkdownResponse,
    KnowledgeFileResponse,
    KnowledgeGraphResponse,
    KnowledgeMarkdownUpdate,
    KnowledgeRevision,
    KnowledgeSearchRequest,
    KnowledgeUploadResponse,
)
from backend.api.entities.tasks import TaskDetail
from backend.api.router import knowledge_graph, knowledge_management
from backend.api.router.knowledge_access import check_personal_route, require_personal_access
from backend.api.router.knowledge_response import respond
from backend.database import get_db
from backend.service import knowledge_service, task_service
from backend.utils.auth import AuthenticatedUser

router = APIRouter(dependencies=[Depends(check_personal_route)], prefix="/knowledge", tags=["knowledge"])
router.include_router(knowledge_management.member_router)
router.include_router(knowledge_management.router)
router.include_router(knowledge_graph.router)


@router.post("/bases", response_model=KnowledgeBaseResponse)
async def create_knowledge_base(
    payload: KnowledgeBaseCreateRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """创建当前用户的逻辑知识库。"""
    knowledge_base = await respond(
        knowledge_service.create_knowledge_base(
            db,
            uid=current_user.uid,
            name=payload.name,
            description=payload.description,
            embedding_model_spec=payload.embedding_model_spec,
        )
    )
    return KnowledgeBaseResponse(
        kb_id=knowledge_base.kb_id,
        name=knowledge_base.name,
        description=knowledge_base.description,
        status=knowledge_base.status,
    )


@router.get("/bases", response_model=list[KnowledgeBaseResponse])
async def list_knowledge_bases(
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """列出当前用户的全部知识库。"""
    knowledge_bases = await knowledge_service.list_knowledge_bases(
        db,
        uid=current_user.uid,
    )
    return [
        KnowledgeBaseResponse(
            kb_id=item.kb_id,
            name=item.name,
            description=item.description,
            status=item.status,
        )
        for item in knowledge_bases
    ]


@router.get("/bases/{kb_id}", response_model=KnowledgeBaseResponse)
async def get_knowledge_base(
    kb_id: str,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """读取当前用户的指定知识库。"""
    knowledge_base = await respond(
        knowledge_service.get_knowledge_base(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
        )
    )
    return KnowledgeBaseResponse(
        kb_id=knowledge_base.kb_id,
        name=knowledge_base.name,
        description=knowledge_base.description,
        status=knowledge_base.status,
    )


@router.delete("/bases/{kb_id}", response_model=KnowledgeBaseDeleteResponse)
async def delete_knowledge_base(
    kb_id: str,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """删除知识库及其全部文件、向量与图谱数据。"""
    result = await respond(
        knowledge_service.delete_knowledge_base(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
        )
    )
    return KnowledgeBaseDeleteResponse(**result)


@router.get("/bases/{kb_id}/files", response_model=list[KnowledgeFileResponse])
async def list_knowledge_files(
    kb_id: str,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """列出当前用户知识库中的全部文件。"""
    knowledge_files = await respond(
        knowledge_service.list_files(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
        )
    )
    return [_knowledge_file_response(item) for item in knowledge_files]


@router.post("/bases/{kb_id}/files", response_model=KnowledgeUploadResponse)
async def upload_knowledge_file(
    kb_id: str,
    current_user: AuthenticatedUser,
    file: UploadFile = File(...),
    folder_id: str | None = Form(default=None),
    auto_parse: bool = Form(default=True),
    auto_index: bool | None = Form(default=None),
    db: AsyncSession = Depends(get_db),
):
    """上传并按请求或库设置选择是否自动入库。"""
    task_id = uuid4().hex if auto_parse else None
    content = await file.read(100 * 1024 * 1024 + 1)
    knowledge_file = await respond(
        knowledge_service.upload_file(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
            file_name=file.filename or "file",
            content=content,
            content_type=file.content_type,
            folder_id=folder_id,
            parse_task_id=task_id,
            auto_index=auto_index,
        )
    )
    return KnowledgeUploadResponse(**_knowledge_file_response(knowledge_file).model_dump(), task_id=task_id)


@router.post("/bases/{kb_id}/files/{file_id}/parse", status_code=202, response_model=TaskDetail)
async def parse_knowledge_file(
    kb_id: str, file_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)
):
    """提交后台任务，解析原文件并生成 Markdown。"""
    return await respond(task_service.create_task(db, current_user.uid, kb_id, "parse", {"file_ids": [file_id]}))


@router.post("/bases/{kb_id}/files/{file_id}/index", status_code=202, response_model=TaskDetail)
async def index_knowledge_file(
    kb_id: str, file_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)
):
    """提交后台任务，确认 Markdown 后分块并入库。"""
    return await respond(task_service.create_task(db, current_user.uid, kb_id, "index", {"file_ids": [file_id]}))


@router.delete(
    "/bases/{kb_id}/files/{file_id}",
    response_model=KnowledgeFileDeleteResponse,
)
async def delete_knowledge_file(
    kb_id: str,
    file_id: str,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """删除知识文件及其解析、索引与图谱数据。"""
    result = await respond(
        knowledge_service.delete_file(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
            file_id=file_id,
        )
    )
    return KnowledgeFileDeleteResponse(**result)


@router.get(
    "/bases/{kb_id}/files/{file_id}/markdown",
    response_model=KnowledgeFileMarkdownResponse,
)
async def get_knowledge_file_markdown(
    kb_id: str,
    file_id: str,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """读取知识文件已解析的 Markdown 产物。"""
    result = await respond(
        knowledge_service.get_file_markdown(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
            file_id=file_id,
        )
    )
    return KnowledgeFileMarkdownResponse(**result)


@router.put("/bases/{kb_id}/files/{file_id}/markdown", response_model=KnowledgeFileMarkdownResponse)
async def save_markdown(
    kb_id: str,
    file_id: str,
    payload: KnowledgeMarkdownUpdate,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """只保存基于当前修订的编辑，重新入库需用户确认。"""
    return await respond(
        knowledge_service.save_markdown(
            db, uid=current_user.uid, kb_id=kb_id, file_id=file_id, **payload.model_dump()
        )
    )


@router.post("/bases/{kb_id}/files/{file_id}/reparse", status_code=202, response_model=TaskDetail)
async def reparse_file(
    kb_id: str,
    file_id: str,
    payload: KnowledgeRevision,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """按当前修订重新解析原文件。"""
    return await respond(
        task_service.create_task(
            db,
            current_user.uid,
            kb_id,
            "parse",
            {"file_ids": [file_id], "expected_revision": payload.expected_revision},
        )
    )


@router.get(
    "/bases/{kb_id}/files/{file_id}/chunks",
    response_model=KnowledgeFileChunksResponse,
)
async def list_knowledge_file_chunks(
    kb_id: str,
    file_id: str,
    current_user: AuthenticatedUser,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """只读列出知识文件已入库的分块。"""
    result = await respond(
        knowledge_service.list_file_chunks(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
            file_id=file_id,
            limit=limit,
            offset=offset,
        )
    )
    return KnowledgeFileChunksResponse(**result)


@router.post(
    "/bases/{kb_id}/search",
    response_model=KnowledgeChunkSearchResponse,
)
async def search_knowledge_chunks(
    kb_id: str,
    payload: KnowledgeChunkSearchRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """检索知识库分块并返回归一化命中。"""
    result = await respond(
        knowledge_service.search_chunks(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
            query=payload.query,
            limit=payload.limit,
            min_score=payload.min_score,
            options=payload.options,
        )
    )
    return KnowledgeChunkSearchResponse(**result)


@router.post("/bases/{kb_id}/files/{file_id}/extract", status_code=202, response_model=TaskDetail)
async def extract_knowledge_file(
    kb_id: str, file_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)
):
    """提交后台任务，抽取图谱实体和关系。"""
    return await respond(
        task_service.create_task(db, current_user.uid, kb_id, "extract", {"file_ids": [file_id]})
    )


@router.get(
    "/bases/{kb_id}/graph",
    response_model=KnowledgeGraphResponse,
)
async def get_knowledge_graph(
    kb_id: str,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """读取知识库全量实体与关系图谱。"""
    result = await respond(
        knowledge_service.get_graph(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
        )
    )
    return KnowledgeGraphResponse(**result)


@router.post(
    "/bases/{kb_id}/entities/search",
    response_model=KnowledgeEntitySearchResponse,
)
async def search_knowledge_entities(
    kb_id: str,
    payload: KnowledgeEntitySearchRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """使用实体向量检索知识库实体。"""
    result = await respond(
        knowledge_service.search_entities(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
            query=payload.query,
            limit=payload.limit,
        )
    )
    return KnowledgeEntitySearchResponse(**result)


@router.post(
    "/bases/{kb_id}/chat",
    response_model=KnowledgeChatResponse,
)
async def chat_with_knowledge_base(
    kb_id: str,
    payload: KnowledgeChatRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """基于知识库检索结果同步生成带引用的回答。"""
    result = await respond(
        knowledge_service.chat(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
            query=payload.query,
            limit=payload.limit,
        )
    )
    return KnowledgeChatResponse(**result)


@router.post("/{knowledge_type}/search")
async def search_knowledge_records(
    knowledge_type: str,
    payload: KnowledgeSearchRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """按知识库绑定模型执行向量检索。"""
    await require_personal_access(payload.kb_id, current_user, db)
    return await respond(
        knowledge_service.search(
            db,
            uid=current_user.uid,
            kb_id=payload.kb_id,
            query=payload.query,
            limit=payload.limit,
            knowledge_type=knowledge_type,
        )
    )


@router.delete("/{knowledge_type}/records")
async def delete_knowledge_records(
    knowledge_type: str,
    payload: KnowledgeDeleteRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """删除绑定知识库中的指定记录。"""
    await require_personal_access(payload.kb_id, current_user, db)
    return await respond(
        knowledge_service.delete_records(
            db,
            uid=current_user.uid,
            kb_id=payload.kb_id,
            record_ids=payload.record_ids,
            knowledge_type=knowledge_type,
        )
    )


@router.get("/{knowledge_type}/status")
async def get_knowledge_status(
    knowledge_type: str,
    current_user: AuthenticatedUser,
    kb_id: str = Query(min_length=1, max_length=128),
    db: AsyncSession = Depends(get_db),
):
    """读取当前用户绑定知识库的集合状态。"""
    await require_personal_access(kb_id, current_user, db)
    return await respond(
        knowledge_service.status(
            db,
            uid=current_user.uid,
            kb_id=kb_id,
            knowledge_type=knowledge_type,
        )
    )


def _knowledge_file_response(knowledge_file) -> KnowledgeFileResponse:
    """将知识文件模型转换为 API 响应。"""
    return KnowledgeFileResponse(
        file_id=knowledge_file.file_id,
        kb_id=knowledge_file.kb_id,
        folder_id=knowledge_file.folder_id,
        original_file_name=knowledge_file.original_file_name,
        original_object_name=knowledge_file.original_object_name,
        markdown_object_name=knowledge_file.markdown_object_name,
        content_type=knowledge_file.content_type,
        file_size=knowledge_file.file_size,
        status=knowledge_file.status,
        error_message=knowledge_file.error_message,
        created_at=knowledge_file.created_at,
        updated_at=knowledge_file.updated_at,
    )
