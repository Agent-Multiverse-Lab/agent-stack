"""宿主文件 API、Agent 和执行节点共用的路径约定。"""

import hashlib
import re
from pathlib import Path

from backend.configs import config


def validate_identity(uid: str, thread_id: str) -> None:
    for label, value in (("uid", uid), ("thread_id", thread_id)):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise ValueError(f"Invalid workspace {label}")


def skill_view_path(uid: str, agent_slug: str) -> Path:
    """稳定的目录供同一用户与角色的文件工具、命令沙箱复用。"""
    validate_identity(uid, "view")
    return Path(config.save_dir).resolve() / "skill-views" / uid / hashlib.sha256(agent_slug.encode()).hexdigest()


def is_skill_view(path: Path, uid: str) -> bool:
    return path.parent == Path(config.save_dir).resolve() / "skill-views" / uid and bool(re.fullmatch(r"[0-9a-f]{64}", path.name))


def skill_directory(uid: str, thread_id: str, skill_root: str | Path | None = None) -> Path:
    """验证只读技能目录，不让工作区文件工具依赖命令服务的数据卷。"""
    validate_identity(uid, thread_id)
    root = Path(config.save_dir).resolve()
    skills = Path(skill_root).absolute() if skill_root else root / "skills"
    if ".." in skills.parts or not (skills.is_relative_to(root / "skills") or is_skill_view(skills, uid)):
        raise ValueError("Invalid skill root for this user")
    _reject_symlinks(skills, root)
    return skills


def _reject_symlinks(path: Path, root: Path) -> None:
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink() or part.is_junction():
            raise ValueError("Shared directories must not contain symlinks")


def workspace_paths(uid: str, thread_id: str, skill_root: str | Path | None = None) -> tuple[Path, Path]:
    """仅供独立沙箱服务使用。项目文件通过 bindings 打开。"""
    skills = skill_directory(uid, thread_id, skill_root)
    root = Path(config.save_dir).resolve()
    workspace = root / "workspaces" / uid
    _reject_symlinks(workspace, root)
    return workspace, skills


def ensure_workspace(uid: str, thread_id: str) -> Path:
    workspace, _ = workspace_paths(uid, thread_id)
    workspace.mkdir(parents=True, exist_ok=True)
    # 仅尝试创建默认目录。若同名项已经存在，保留原样，避免跟随链接或阻断其他文件的访问。
    try:
        (workspace / "outputs").mkdir()
    except FileExistsError:
        pass
    return workspace
