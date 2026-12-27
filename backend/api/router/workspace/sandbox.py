from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.responses.files import download_response
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.sandbox import management as docker_sandbox_service
from backend.services.workspace_service import MAX_ARTIFACT_DOWNLOAD_BYTES
from backend.services.workspace_service import files as workspace_files

from .sandbox_settings import router as settings_router
from .schemas import (
    DockerRuntimeResponse,
    SandboxFileContentResponse,
    SandboxFileOperationResponse,
    SandboxFileRenameRequest,
    SandboxFileSaveAsRequest,
    SandboxFileUpdateRequest,
    SandboxWorkspaceEntry,
    SandboxWorkspaceResponse,
    WorkspaceDirectoryRequest,
)

router = APIRouter(prefix="/sandbox", tags=["sandbox"])
router.include_router(settings_router)


@router.get("/runtime", response_model=list[DockerRuntimeResponse])
async def docker_instances(current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    """列出当前用户可访问的 Docker 执行，不唤醒环境。"""
    if config.sandbox_provider != "docker":
        raise HTTPException(status_code=404, detail="Docker 未启用")
    return await docker_sandbox_service.list_instances(db, str(current_user.uid))


@router.post("/runtime/{generation}/commands/{command_id}/cancel", status_code=202)
async def cancel_docker_command(
    generation: str, command_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db),
):
    """请求终止此容器中的一条命令，保留同一执行的其他命令。"""
    if config.sandbox_provider != "docker":
        raise HTTPException(status_code=404, detail="Docker 未启用")
    try:
        await docker_sandbox_service.request_command_cancel(db, str(current_user.uid), generation, command_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "cancelling"}


@router.post("/runtime/{generation}/rebuild", status_code=202)
async def rebuild_docker_instance(generation: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    """请求回收空闲实例，下一条命令按需创建新容器。"""
    if config.sandbox_provider != "docker":
        raise HTTPException(status_code=404, detail="Docker 未启用")
    try:
        await docker_sandbox_service.request_rebuild(db, str(current_user.uid), generation)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "releasing"}


def _raise_sandbox_http_error(exc: Exception) -> None:
    # 主机文件错误可能包含真实挂载路径，只向 API 暴露业务错误。
    detail = exc.strerror if isinstance(exc, OSError) and exc.filename else str(exc)
    if isinstance(exc, FileExistsError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail) from exc
    if isinstance(exc, (LookupError, FileNotFoundError)):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=detail,
        ) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=detail,
        ) from exc
    raise HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail=detail,
    ) from exc


@router.get("/workspace", response_model=SandboxWorkspaceResponse)
async def list_workspace(
    current_user: AuthenticatedUser,
    thread_id: str = Query(min_length=1),
    path: str = Query(default="/workspace"),
    db: AsyncSession = Depends(get_db),
) -> SandboxWorkspaceResponse:
    try:
        return await workspace_files.list_workspace(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.get("/workspace/content", response_model=SandboxFileContentResponse)
async def read_workspace_file(
    current_user: AuthenticatedUser,
    thread_id: str = Query(min_length=1),
    path: str = Query(min_length=1),
    editable: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
) -> SandboxFileContentResponse:
    try:
        return await workspace_files.read_workspace_file(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
            editable=editable,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.get("/workspace/download")
async def download_workspace_file(
    current_user: AuthenticatedUser,
    thread_id: str = Query(min_length=1),
    path: str = Query(min_length=1, max_length=4096),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        content, filename = await workspace_files.download_workspace_file(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)
    response = download_response(content, filename)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/workspace/save-as", status_code=status.HTTP_201_CREATED, response_model=SandboxFileOperationResponse)
async def save_workspace_copy(
    request: SandboxFileSaveAsRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> SandboxFileOperationResponse:
    try:
        path = await workspace_files.save_workspace_copy(
            db, uid=current_user.uid, user_id=current_user.id, **request.model_dump(),
        )
        return SandboxFileOperationResponse(path=path)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.post("/workspace/rename", response_model=SandboxFileOperationResponse)
async def rename_workspace_file(
    request: SandboxFileRenameRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> SandboxFileOperationResponse:
    try:
        path = await workspace_files.mutate_workspace_file(
            db, uid=current_user.uid, operation="rename", **request.model_dump(),
        )
        return SandboxFileOperationResponse(path=path)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.put("/workspace/content", status_code=status.HTTP_204_NO_CONTENT)
async def update_workspace_file(
    request: SandboxFileUpdateRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        await workspace_files.mutate_workspace_file(
            db, uid=current_user.uid, operation="write", **request.model_dump(),
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.delete("/workspace/file", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace_file(
    current_user: AuthenticatedUser,
    thread_id: str = Query(min_length=1),
    path: str = Query(min_length=1, max_length=4096),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        await workspace_files.mutate_workspace_file(
            db, uid=current_user.uid, thread_id=thread_id, path=path, operation="delete",
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.post("/workspace/upload", response_model=SandboxWorkspaceEntry)
async def upload_workspace_file(
    request: Request,
    current_user: AuthenticatedUser,
    thread_id: str = Form(min_length=1),
    path: str = Form(default="/workspace"),
    relative_path: str | None = Form(default=None, max_length=4096),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> SandboxWorkspaceEntry:
    try:
        # FastAPI 会把空表单字段折叠为默认值，不能让无效路径退回可覆盖的旧上传。
        values = (await request.form()).getlist("relative_path")
        if len(values) > 1 or (values and relative_path is None):
            raise ValueError("Invalid upload path")
        content = await file.read(MAX_ARTIFACT_DOWNLOAD_BYTES + 1)
        return await workspace_files.upload_workspace_file(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
            filename=file.filename or "uploaded_file",
            content=content,
            relative_path=relative_path,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.post("/workspace/directories", response_model=SandboxFileOperationResponse, status_code=201)
async def create_directory(
    payload: WorkspaceDirectoryRequest, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db),
):
    try:
        path = await workspace_files.create_directory(db, uid=current_user.uid, path=payload.path)
        return SandboxFileOperationResponse(path=path)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.delete("/workspace/directory", status_code=status.HTTP_204_NO_CONTENT)
async def delete_directory(
    current_user: AuthenticatedUser,
    path: str = Query(min_length=1, max_length=4096),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        await workspace_files.delete_directory(db, uid=current_user.uid, path=path)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)
