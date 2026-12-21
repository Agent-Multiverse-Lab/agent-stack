from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.entities.workspace import (
    WorkspaceDirectoryRequest,
    WorkspaceEntry,
    WorkspaceFileContentResponse,
    WorkspaceFileOperationResponse,
    WorkspaceFileRenameRequest,
    WorkspaceFileUpdateRequest,
    WorkspaceResponse,
)
from backend.database import get_db
from backend.service import workspace_service
from backend.utils.auth import AuthenticatedUser
from backend.workspace.bindings import WorkdirUnavailable
from backend.workspace.filesystem import MAX_ARTIFACT_DOWNLOAD_BYTES

router = APIRouter(prefix="/workspace", tags=["workspace"])


def _raise_workspace_http_error(exc: Exception) -> None:
    # 主机文件错误可能包含真实挂载路径，只向 API 暴露业务错误。
    detail = exc.strerror if isinstance(exc, OSError) and exc.filename else str(exc)
    if isinstance(exc, (FileExistsError, WorkdirUnavailable)):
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


@router.get("/tree", response_model=WorkspaceResponse)
async def list_workspace(
    current_user: AuthenticatedUser,
    thread_id: str | None = Query(None, min_length=1),
    path: str | None = Query(None, min_length=1, max_length=4096),
    db: AsyncSession = Depends(get_db),
) -> WorkspaceResponse:
    try:
        return await workspace_service.list_workspace(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_workspace_http_error(exc)


@router.get("/file", response_model=WorkspaceFileContentResponse)
async def read_workspace_file(
    current_user: AuthenticatedUser,
    thread_id: str | None = Query(None, min_length=1),
    path: str = Query(min_length=1),
    editable: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
) -> WorkspaceFileContentResponse:
    try:
        return await workspace_service.read_workspace_file(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
            editable=editable,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_workspace_http_error(exc)


@router.get("/download")
async def download_workspace_file(
    current_user: AuthenticatedUser,
    thread_id: str | None = Query(None, min_length=1),
    path: str = Query(min_length=1, max_length=4096),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        content, filename = await workspace_service.download_workspace_file(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_workspace_http_error(exc)
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "no-store",
        },
    )


@router.post("/rename", response_model=WorkspaceFileOperationResponse)
async def rename_workspace_file(
    request: WorkspaceFileRenameRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> WorkspaceFileOperationResponse:
    try:
        path = await workspace_service.mutate_workspace_file(
            db,
            uid=current_user.uid,
            operation="rename",
            **request.model_dump(),
        )
        return WorkspaceFileOperationResponse(path=path)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_workspace_http_error(exc)


@router.put("/file", status_code=status.HTTP_204_NO_CONTENT)
async def update_workspace_file(
    request: WorkspaceFileUpdateRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        await workspace_service.mutate_workspace_file(
            db,
            uid=current_user.uid,
            operation="write",
            **request.model_dump(),
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_workspace_http_error(exc)


@router.delete("/file", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace_file(
    current_user: AuthenticatedUser,
    thread_id: str | None = Query(None, min_length=1),
    path: str = Query(min_length=1, max_length=4096),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        await workspace_service.mutate_workspace_file(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
            operation="delete",
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_workspace_http_error(exc)


@router.post("/directory", status_code=201)
async def create_directory(
    request: WorkspaceDirectoryRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> WorkspaceFileOperationResponse:
    try:
        path = await workspace_service.create_directory(db, uid=current_user.uid, **request.model_dump())
        return WorkspaceFileOperationResponse(path=path)
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_workspace_http_error(exc)


@router.post("/upload", response_model=WorkspaceEntry)
async def upload_workspace_file(
    current_user: AuthenticatedUser,
    thread_id: str | None = Form(None, min_length=1),
    path: str | None = Form(None, min_length=1, max_length=4096),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> WorkspaceEntry:
    try:
        content = await file.read(MAX_ARTIFACT_DOWNLOAD_BYTES + 1)
        return await workspace_service.upload_workspace_file(
            db,
            uid=current_user.uid,
            thread_id=thread_id,
            path=path,
            filename=file.filename or "uploaded_file",
            content=content,
        )
    except (LookupError, ValueError, RuntimeError, OSError) as exc:
        _raise_workspace_http_error(exc)
