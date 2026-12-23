from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.entities.sandbox import (
    SandboxFileContentResponse,
    SandboxFileOperationResponse,
    SandboxFileRenameRequest,
    SandboxFileSaveAsRequest,
    SandboxFileUpdateRequest,
    SandboxWorkspaceEntry,
    SandboxWorkspaceResponse,
)
from backend.api.responses.files import download_response
from backend.database import get_db
from backend.service import sandbox_service
from backend.workspace.filesystem import MAX_ARTIFACT_DOWNLOAD_BYTES

router = APIRouter(prefix="/sandbox", tags=["sandbox"])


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
        return await sandbox_service.list_workspace(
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
        return await sandbox_service.read_workspace_file(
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
        content, filename = await sandbox_service.download_workspace_file(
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
        path = await sandbox_service.save_workspace_copy(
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
        path = await sandbox_service.mutate_workspace_file(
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
        await sandbox_service.mutate_workspace_file(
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
        await sandbox_service.mutate_workspace_file(
            db, uid=current_user.uid, thread_id=thread_id, path=path, operation="delete",
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)


@router.post("/workspace/upload", response_model=SandboxWorkspaceEntry)
async def upload_workspace_file(
    current_user: AuthenticatedUser,
    thread_id: str = Form(min_length=1),
    path: str = Form(default="/workspace"),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> SandboxWorkspaceEntry:
    try:
        content = await file.read(MAX_ARTIFACT_DOWNLOAD_BYTES + 1)
        return await sandbox_service.upload_workspace_file(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
            filename=file.filename or "uploaded_file",
            content=content,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_sandbox_http_error(exc)

