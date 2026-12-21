"""文件工具使用账号工作区。项目挂载就绪前不向模型提供命令入口。"""

from __future__ import annotations

from deepagents.backends import BackendProtocol, CompositeBackend, FilesystemBackend
from deepagents.backends.protocol import PERMISSION_DENIED, EditResult, FileUploadResponse, WriteResult
from deepagents.middleware.filesystem import FilesystemMiddleware

from backend.agents.backends.memories_backend import UserMemoriesBackend
from backend.agents.backends.sandbox.service_backend import UnroutedFiles
from backend.agents.backends.workspace_backend import WorkspaceBackend
from backend.agents.base_context import BaseContext
from backend.workspace.bindings import open_workdir
from backend.workspace.filesystem import WORKSPACE_PATH
from backend.workspace.paths import skill_directory

EVICT_TOOL_EXEMPT = {"read_file"}  # 直接返回 read_file 的长结果，避免写入部分后端

# 智能体可见的虚拟路径前缀（组合路由的键，建议以 / 结尾）
ROUTE_SKILL = "/skill/"
ROUTE_MEMORY = "/memory/"
ROUTE_WORKSPACE = f"{WORKSPACE_PATH}/"


class _ReadOnlySkillBackend(FilesystemBackend):
    """宿主文件工具遵循与沙箱服务中 /skill 挂载相同的只读约束。"""

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(error=PERMISSION_DENIED)

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(error=PERMISSION_DENIED)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(path=path, error=PERMISSION_DENIED) for path, _ in files]


def create_composite_backend(context: BaseContext, *, include_memory: bool = True) -> CompositeBackend:
    """主、子 Agent 共用用户目录，只有主 Agent 装配长期记忆。"""
    skill_root = skill_directory(context.uid, context.thread_id, context.skill_root)
    files = open_workdir(context.uid, context.workdir_path)
    routes: dict[str, BackendProtocol] = {
        ROUTE_SKILL: _ReadOnlySkillBackend(root_dir=skill_root, virtual_mode=True),
        ROUTE_WORKSPACE: WorkspaceBackend(files),
    }
    if include_memory:
        routes[ROUTE_MEMORY] = UserMemoriesBackend(uid=context.uid)
    return CompositeBackend(
        default=UnroutedFiles(),
        routes=routes,
        artifacts_root=f"{ROUTE_WORKSPACE}{files.workdir}/outputs",
    )


# 原生 FilesystemMiddleware 会将工具直接绑定到后端。
class CustomFilesystemMiddleware(FilesystemMiddleware):
    async def awrap_tool_call(self, request, handler):
        tool_results = await handler(request)

        if self._tool_token_limit_before_evict is None:
            return tool_results

        if request.tool_call["name"] in EVICT_TOOL_EXEMPT:
            return tool_results

        return await self._aintercept_large_tool_result(tool_results, request.runtime)

    def wrap_tool_call(self, request, handler):
        tool_results = handler(request)

        if self._tool_token_limit_before_evict is None:
            return tool_results

        if request.tool_call["name"] in EVICT_TOOL_EXEMPT:
            return tool_results

        return self._intercept_large_tool_result(tool_results, request.runtime)


def create_custom_filesystem_middleware(
    tool_token_limit_before_evict: int | None = None,
    *,
    context: BaseContext,
    backend: BackendProtocol | None = None,
) -> CustomFilesystemMiddleware:
    """子 Agent 未显式传入后端时，只装配工作区和只读技能。"""
    return CustomFilesystemMiddleware(
        backend=backend if backend is not None else create_composite_backend(context, include_memory=False),
        tool_token_limit_before_evict=tool_token_limit_before_evict,
    )
