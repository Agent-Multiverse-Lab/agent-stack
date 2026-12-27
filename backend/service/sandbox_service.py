"""会话工作区 API 的鉴权和响应适配，文件由宿主 Workspace 持有。"""

from __future__ import annotations

import asyncio
import posixpath
import stat
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentSessionRepository
from backend.configs import config
from backend.database.models import AgentSession, Project
from backend.service.attachment_service import download_attachment
from backend.service.project_service import lock_workspace_bindings
from backend.workspace.bindings import workspace_root_for
from backend.workspace.filesystem import (
    MAX_FILE_PREVIEW_CHARS,
    MAX_FILE_PREVIEW_LINES,
    MAX_FOLDER_DEPTH,
    WORKSPACE_PATH,
    WorkspaceFiles,
    normalize_workspace_path,
)
from backend.workspace.paths import ensure_workspace

_CODE_EXTENSIONS = {
    ".c",
    ".cpp",
    ".css",
    ".go",
    ".html",
    ".java",
    ".js",
    ".jsx",
    ".py",
    ".rs",
    ".sh",
    ".sql",
    ".ts",
    ".tsx",
    ".vue",
}
_DATA_EXTENSIONS = {
    ".csv",
    ".json",
    ".jsonl",
    ".parquet",
    ".toml",
    ".xml",
    ".yaml",
    ".yml",
}
_IMAGE_EXTENSIONS = {
    ".avif",
    ".bmp",
    ".gif",
    ".jpeg",
    ".jpg",
    ".png",
    ".svg",
    ".webp",
}


class SandboxWorkspaceEntry(BaseModel):
    name: str
    path: str
    kind: str
    size: int | None = None
    modified_at: str = ""
    file_type: str | None = None


class SandboxWorkspaceResponse(BaseModel):
    thread_id: str
    sandbox_id: str
    docker_runtime_enabled: bool = Field(default_factory=lambda: config.sandbox_provider == "docker")
    status: str = "running"
    path: str
    entries: list[SandboxWorkspaceEntry] = Field(default_factory=list)


class SandboxFileContentResponse(BaseModel):
    thread_id: str
    sandbox_id: str
    path: str
    content: str
    encoding: str = "utf-8"
    truncated: bool = False


def _file_type(path: str) -> str | None:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in _CODE_EXTENSIONS:
        return "code"
    if suffix in _DATA_EXTENSIONS:
        return "data"
    if suffix in _IMAGE_EXTENSIONS:
        return "image"
    return "document" if suffix else None


async def _owned_workspace(db: AsyncSession, uid: str, thread_id: str) -> WorkspaceFiles:
    # @personal 仅用于本人文件面板，不能作为会话 ID 传入运行入口。
    if thread_id == "@personal":
        return WorkspaceFiles(await asyncio.to_thread(ensure_workspace, uid, "personal"))
    agent_session = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(thread_id, uid)
    if agent_session is None:
        raise LookupError("Agent session not found")
    root = await asyncio.to_thread(workspace_root_for, uid, thread_id, getattr(agent_session, "workdir_path", None))
    return WorkspaceFiles(root)


async def list_workspace(
    db: AsyncSession,
    *,
    uid: str,
    thread_id: str,
    path: str,
) -> SandboxWorkspaceResponse:
    workspace_path = normalize_workspace_path(path)
    thread_id = thread_id.strip()
    files = await _owned_workspace(db, uid, thread_id)
    entries = []
    for name, info in await asyncio.to_thread(files.list_dir, workspace_path):
        item_path = posixpath.join(workspace_path, name)
        is_directory = stat.S_ISDIR(info.st_mode)
        entries.append(
            SandboxWorkspaceEntry(
                name=name,
                path=item_path,
                kind="directory" if is_directory else "file",
                size=None if is_directory else info.st_size,
                modified_at=datetime.fromtimestamp(info.st_mtime, UTC).isoformat(),
                file_type=None if is_directory else _file_type(item_path),
            )
        )

    entries.sort(key=lambda entry: (entry.kind != "directory", entry.name.lower()))
    return SandboxWorkspaceResponse(
        thread_id=thread_id,
        # 兼容前端现有字段，标识持久工作区，访问文件无需创建运行实例。
        sandbox_id=f"workspace:{uid}",
        path=workspace_path,
        entries=entries,
    )


async def read_workspace_file(
    db: AsyncSession,
    *,
    uid: str,
    thread_id: str,
    path: str,
    editable: bool = False,
) -> SandboxFileContentResponse:
    workspace_path = normalize_workspace_path(path)
    thread_id = thread_id.strip()
    files = await _owned_workspace(db, uid, thread_id)
    content = await asyncio.to_thread(files.read_text, workspace_path)
    if editable:
        truncated = len(content) > MAX_FILE_PREVIEW_CHARS
    else:
        lines = content.splitlines(keepends=True)
        truncated = len(lines) > MAX_FILE_PREVIEW_LINES or len(content) > MAX_FILE_PREVIEW_CHARS
        if len(lines) > MAX_FILE_PREVIEW_LINES:
            content = "".join(lines[:MAX_FILE_PREVIEW_LINES])
    return SandboxFileContentResponse(
        thread_id=thread_id,
        sandbox_id=f"workspace:{uid}",
        path=workspace_path,
        content=content[:MAX_FILE_PREVIEW_CHARS],
        truncated=truncated,
    )


async def download_workspace_file(
    db: AsyncSession,
    *,
    uid: str,
    thread_id: str,
    path: str,
) -> tuple[bytes, str]:
    workspace_path = normalize_workspace_path(path)
    files = await _owned_workspace(db, uid, thread_id.strip())
    content = await asyncio.to_thread(files.download, workspace_path)
    return content, posixpath.basename(workspace_path)


async def save_workspace_copy(
    db: AsyncSession,
    *,
    uid: str,
    user_id: int,
    thread_id: str,
    destination: str,
    name: str,
    path: str | None = None,
    file_id: str | None = None,
) -> str:
    """仅向当前用户的已存在目录写入新副本，保留原件与同名文件。"""
    if (path is None) == (file_id is None):
        raise ValueError("请选择一个工作区文件或附件")
    directory = normalize_workspace_path(destination)
    files = await _owned_workspace(db, uid, thread_id.strip())
    if file_id is not None:
        content, _ = await download_attachment(db, user_id=user_id, attachment_id=file_id)
    else:
        content = await asyncio.to_thread(files.download, normalize_workspace_path(path or ""))
    filename = name.strip()
    await asyncio.to_thread(files.upload, directory, filename, content, create_only=True)
    return posixpath.join(directory, filename)


async def mutate_workspace_file(
    db: AsyncSession,
    *,
    uid: str,
    thread_id: str,
    path: str,
    operation: Literal["rename", "write", "delete"],
    name: str | None = None,
    content: str | None = None,
    previous_content: str | None = None,
) -> str:
    workspace_path = normalize_workspace_path(path)
    files = await _owned_workspace(db, uid, thread_id.strip())
    if operation == "rename":
        return await asyncio.to_thread(files.rename, workspace_path, name or "")
    if operation == "write":
        if content is None or previous_content is None:
            raise ValueError("Only complete UTF-8 text files can be edited")
        await asyncio.to_thread(files.save, workspace_path, content, previous_content)
    elif operation == "delete":
        await asyncio.to_thread(files.delete, workspace_path)
    else:
        raise ValueError("Unknown file operation")
    return workspace_path


def _upload_subdirs(parent: str, filename: str, relative_path: str) -> tuple[str, ...]:
    parts = relative_path.split("/")
    if (
        parts[-1] != filename
        or any(part in {"", ".", ".."} or part[-1].isspace() or len(part.encode()) > 255 for part in parts)
        or (len(parts[0]) == 2 and parts[0][0].isalpha() and parts[0][1] == ":")
    ):
        raise ValueError("Invalid upload path or file name")
    path = normalize_workspace_path(f"{parent}/{relative_path}")
    if len(path.encode()) > 4096 or len(PurePosixPath(path).relative_to(WORKSPACE_PATH).parts) > MAX_FOLDER_DEPTH:
        raise ValueError("Upload path is too long or too deep")
    return tuple(parts[:-1])


async def upload_workspace_file(
    db: AsyncSession,
    *,
    uid: str,
    thread_id: str,
    path: str,
    filename: str,
    content: bytes,
    relative_path: str | None = None,
) -> SandboxWorkspaceEntry:
    target_dir = normalize_workspace_path(path)
    subdirs = ()
    if relative_path is not None:
        if thread_id.strip() != "@personal":
            raise ValueError("Relative uploads require the personal workspace")
        subdirs = _upload_subdirs(target_dir, filename, relative_path)
        clean_filename = filename
    else:
        clean_filename = filename.strip()
    files = await _owned_workspace(db, uid, thread_id.strip())
    await asyncio.to_thread(
        files.upload, target_dir, clean_filename, content, subdirs=subdirs, create_only=relative_path is not None,
    )
    destination_path = posixpath.join(target_dir, *subdirs, clean_filename)
    return SandboxWorkspaceEntry(
        name=clean_filename,
        path=destination_path,
        kind="file",
        size=len(content),
        modified_at=datetime.now(UTC).isoformat(),
        file_type=_file_type(destination_path),
    )


async def create_directory(db: AsyncSession, *, uid: str, path: str) -> str:
    directory = normalize_workspace_path(path)
    files = await _owned_workspace(db, uid, "@personal")
    await asyncio.to_thread(files.mkdir, directory)
    return directory


async def delete_directory(db: AsyncSession, *, uid: str, path: str) -> None:
    directory = normalize_workspace_path(path)
    if directory in {WORKSPACE_PATH, f"{WORKSPACE_PATH}/outputs"}:
        raise ValueError("Cannot delete a reserved workspace directory")
    relative = directory.removeprefix(WORKSPACE_PATH + "/")
    prefix = relative + "/"
    await lock_workspace_bindings(db, uid)
    # 以完整路径段匹配，目录名中的 % 和 _ 必须按字面处理。隐式项目也受保护。
    bindings = [
        exists().where(
            model.uid == uid, model.deleted_at.is_(None),
            or_(model.workdir_path == relative, func.substr(model.workdir_path, 1, len(prefix)) == prefix),
        )
        for model in (Project, AgentSession)
    ]
    if await db.scalar(select(or_(*bindings))):
        raise FileExistsError("This folder contains a project or session working directory")
    files = await _owned_workspace(db, uid, "@personal")
    await asyncio.to_thread(files.delete_directory, directory)
