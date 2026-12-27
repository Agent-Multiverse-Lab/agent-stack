"""持久文件和虚拟路径，独立于沙箱执行环境。"""

from .bindings import allocate_directory, open_workdir, project_directory_base, require_workdir, workspace_root_for
from .filesystem import MAX_ARTIFACT_DOWNLOAD_BYTES, WORKSPACE_PATH, WorkspaceFiles, normalize_workspace_path
from .paths import ensure_workspace, is_skill_view, skill_view_path, validate_identity, workspace_paths

__all__ = [
    "MAX_ARTIFACT_DOWNLOAD_BYTES",
    "WORKSPACE_PATH",
    "WorkspaceFiles",
    "allocate_directory",
    "ensure_workspace",
    "is_skill_view",
    "normalize_workspace_path",
    "open_workdir",
    "project_directory_base",
    "require_workdir",
    "skill_view_path",
    "validate_identity",
    "workspace_paths",
    "workspace_root_for",
]
