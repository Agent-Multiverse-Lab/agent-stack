"""提及候选只展示当前用户的工作区路径，不读取文件内容。"""

import asyncio
from dataclasses import dataclass
from heapq import nsmallest

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentSessionRepository
from backend.database.repositories import ProjectRepository
from backend.workspace.bindings import open_workdir
from backend.workspace.filesystem import WorkspaceFiles
from backend.workspace.paths import workspace_paths

_EXCLUDE_DIRS = frozenset({"node_modules", "venv", "__pycache__", "dist", "build"})
_MAX_RESULTS = 50


@dataclass(frozen=True)
class MentionFile:
    name: str
    path: str
    is_dir: bool


def _search_workspace(uid: str, thread_id: str | None, query: str, workdir: str | None = None) -> list[MentionFile]:
    # 新对话尚无 thread_id。路径按 uid 隔离，查询只解析路径，不创建会话或目录。
    root, _ = workspace_paths(uid, thread_id or "mention")
    if workdir:
        root = open_workdir(uid, workdir).root
    needle = query.strip().casefold().removeprefix("/workspace/").rstrip("/")

    def matches():
        entries = WorkspaceFiles(root).walk_visible(
            exclude_dirs=_EXCLUDE_DIRS, max_entries=10_000, max_depth=32 if needle else 1,
        )
        for name, path, is_dir in entries:
            folded = name.casefold()
            if not needle:
                rank = 0 if is_dir else 1
            elif folded == needle:
                rank = 0
            elif folded.startswith(needle):
                rank = 1
            elif needle in folded:
                rank = 2
            elif needle in path.removeprefix("/workspace").casefold():
                rank = 3
            else:
                continue
            yield rank, len(path) if needle else 0, folded, path, name, is_dir

    try:
        best = nsmallest(_MAX_RESULTS, matches())
    except FileNotFoundError:
        return []
    return [
        MentionFile(name=name, path=path + "/" if is_dir else path, is_dir=is_dir)
        for _, _, _, path, name, is_dir in best
    ]


async def search_files(
    db: AsyncSession, *, uid: str, thread_id: str | None, query: str, project_id: str | None = None,
) -> list[MentionFile]:
    workdir = None
    if thread_id is not None:
        session = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(thread_id, uid)
        if session is None:
            raise LookupError("Agent session not found")
        workdir = getattr(session, "workdir_path", None)
    elif project_id is not None:
        project = await ProjectRepository(db).require_for_user(uid, project_id)
        workdir = project.workdir_path
    return await asyncio.to_thread(_search_workspace, uid, thread_id, query, workdir)
