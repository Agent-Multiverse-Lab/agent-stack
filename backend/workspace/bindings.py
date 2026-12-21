"""项目绑定负责把已鉴权会话解析到现有工作目录。"""

import asyncio
import re
import unicodedata
from datetime import datetime
from pathlib import Path, PurePosixPath
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.database.repositories import ProjectRepository
from backend.workspace.filesystem import WORKSPACE_PATH, WorkspaceFiles, normalize_workspace_path
from backend.workspace.paths import validate_identity


class WorkdirUnavailable(ValueError):
    def __init__(self) -> None:
        super().__init__("项目工作目录已不存在或无法访问，请恢复原目录后重试")


def relative_path(path: str) -> str:
    if not path or path.startswith("/") or len(path) > 1024 or any(part in ("", ".", "..") or len(part.encode()) > 255 for part in path.split("/")):
        raise ValueError("请选择工作区内的有效相对路径")
    normalize_workspace_path(f"{WORKSPACE_PATH}/{path}")
    return path


def user_workspace(uid: str, *, create: bool = False) -> Path:
    validate_identity(uid, "workspace")
    root = Path(config.user_data_dir).resolve()
    if create:
        root.mkdir(parents=True, exist_ok=True)
    path = f"shared/{uid}/workspace"
    files = WorkspaceFiles(root)
    if create:
        files.ensure_directory(f"{WORKSPACE_PATH}/{path}")
    else:
        files.require_directory(f"{WORKSPACE_PATH}/{path}")
    return root / path


def open_workdir(uid: str, relative: str) -> WorkspaceFiles:
    """只打开现有绑定。缺失的任务目录不能被读、上传或运行操作重新创建。"""
    relative_path(relative)
    try:
        files = WorkspaceFiles(user_workspace(uid), relative)
        files.require_directory(f"{WORKSPACE_PATH}/{relative}")
        return files
    except (OSError, ValueError) as exc:
        raise WorkdirUnavailable from exc


async def session_files(db: AsyncSession, uid: str, project_id: str) -> WorkspaceFiles:
    project = await ProjectRepository(db).require_for_user(uid, project_id)
    return await asyncio.to_thread(open_workdir, uid, str(project.workdir_path))


def allocate_task(uid: str, project_id: UUID, text: str, reserved: set[str]) -> str:
    date = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    words = re.findall("[a-zA-Z0-9]+", text)[:4]
    han = any(unicodedata.name(c, "").startswith(("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH", "IDEOGRAPHIC NUMBER ZERO")) for c in text)
    prefix = "" if han else "-".join(words).lower()[:40].rstrip("-")
    base = f"agents/tasks/{date}/{prefix or 'new-chat'}-{project_id.hex[:6]}"
    files = WorkspaceFiles(user_workspace(uid, create=True))
    suffix = 0
    while True:
        path = f"{base}-{suffix}" if suffix else base
        if path in reserved:
            suffix += 1
            continue
        try:
            files.mkdir(f"{WORKSPACE_PATH}/{path}", parents=True)
            return path
        except FileExistsError:
            suffix += 1


def scoped_path(files: WorkspaceFiles, path: str | None) -> str:
    root = PurePosixPath(WORKSPACE_PATH, files.workdir)
    target = normalize_workspace_path(path if path is not None else str(root))
    if not PurePosixPath(target).is_relative_to(root):
        raise ValueError("路径超出当前项目目录")
    return target
