"""宿主文件 API、Agent 和执行节点共用的路径约定。"""

import re
from pathlib import Path

from src.configs import config


def validate_identity(uid: str, thread_id: str) -> None:
    for label, value in (("uid", uid), ("thread_id", thread_id)):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise ValueError(f"Invalid workspace {label}")


def workspace_paths(uid: str, thread_id: str, skill_root: str | Path | None = None) -> tuple[Path, Path]:
    """同一用户沿用已有工作目录。会话归属由上层鉴权。"""
    validate_identity(uid, thread_id)
    root = Path(config.save_dir).resolve()
    workspace = root / "workspaces" / uid
    skills = Path(skill_root).absolute() if skill_root else root / "skills"
    if ".." in skills.parts or not skills.is_relative_to(root / "skills"):
        raise ValueError("skill_root must be inside SAVE_DIR/skills")
    for path in (workspace, skills):
        for part in (path, *path.parents):
            if part == root:
                break
            if part.is_symlink() or part.is_junction():
                raise ValueError("Shared directories must not contain symlinks")
    return workspace, skills


def ensure_workspace(uid: str, thread_id: str) -> Path:
    workspace, _ = workspace_paths(uid, thread_id)
    workspace.mkdir(parents=True, exist_ok=True)
    outputs = workspace / "outputs"
    if outputs.is_symlink() or outputs.is_junction():
        raise ValueError("Invalid workspace outputs directory")
    outputs.mkdir(exist_ok=True)
    return workspace
