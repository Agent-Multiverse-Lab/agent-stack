"""会话持久化相对目录。API、文件工具和执行节点共享 /workspace 虚拟根。"""

import asyncio
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.services.workspace_service.filesystem import WORKSPACE_PATH, WorkspaceFiles, normalize_workspace_path
from backend.services.workspace_service.paths import ensure_workspace, validate_identity, workspace_paths


class WorkdirUnavailable(ValueError):
    def __init__(self) -> None:
        super().__init__("项目工作目录不存在或无法访问，请恢复原目录后重试")


def relative_path(path: str) -> str:
    if not path or len(path) > 1024 or any(part in ("", ".", "..") or len(part.encode()) > 255 for part in path.split("/")):
        raise ValueError("请选择工作区内的有效相对路径")
    normalize_workspace_path(f"{WORKSPACE_PATH}/{path}")
    return path


def open_workdir(uid: str, relative: str) -> WorkspaceFiles:
    """只打开现有绑定。缺失的目录不能由上传或运行隐式重建。"""
    relative_path(relative)
    try:
        root, _ = workspace_paths(uid, "workspace")
        WorkspaceFiles(root).require_directory(f"{WORKSPACE_PATH}/{relative}")
        return WorkspaceFiles(root / relative)
    except (OSError, ValueError) as exc:
        raise WorkdirUnavailable from exc


def workspace_root_for(uid: str, thread_id: str, workdir: str | None) -> Path:
    validate_identity(uid, thread_id)
    if workdir is not None:
        files = open_workdir(uid, workdir)
        files.ensure_directory(f"{WORKSPACE_PATH}/outputs")
        return files.root
    return ensure_workspace(uid, thread_id)


async def require_workdir(uid: str, workdir: str | None) -> None:
    if workdir is not None:
        await asyncio.to_thread(open_workdir, uid, workdir)


def project_directory_base(uid: str, project_id: str) -> str:
    validate_identity(uid, project_id)
    return f"projects/{_date()}/{project_id[:6]}"


def _date() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")


def allocate_directory(uid: str, base: str, reserved: set[str] | None = None) -> str:
    files = WorkspaceFiles(ensure_workspace(uid, "workspace"))
    suffix = 0
    while True:
        path = f"{base}-{suffix}" if suffix else base
        if reserved and path in reserved:
            suffix += 1
            continue
        try:
            files.mkdir(f"{WORKSPACE_PATH}/{path}", parents=True)
            return path
        except FileExistsError:
            suffix += 1
