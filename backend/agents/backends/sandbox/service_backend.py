"""CompositeBackend 的命令入口。未路由的文件请求不能隐式执行 Shell。"""

import asyncio

from deepagents.backends.protocol import (
    PERMISSION_DENIED,
    BackendProtocol,
    EditResult,
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    SandboxBackendProtocol,
    WriteResult,
)

from backend.agents.base_context import BaseContext
from backend.sandbox import client


class UnroutedFiles(BackendProtocol):
    """未匹配授权目录的文件操作一律拒绝。"""

    def ls(self, path):
        return LsResult(entries=[]) if path == "/" else LsResult(error=PERMISSION_DENIED)

    def glob(self, pattern, path=None):
        return GlobResult(matches=[]) if path in (None, "/") else GlobResult(error=PERMISSION_DENIED)

    def grep(self, pattern, path=None, glob=None):
        return GrepResult(matches=[]) if path in (None, "/") else GrepResult(error=PERMISSION_DENIED)

    def read(self, file_path, offset=0, limit=2000):
        return ReadResult(error=PERMISSION_DENIED)

    def write(self, file_path, content):
        return WriteResult(error=PERMISSION_DENIED)

    def edit(self, file_path, old_string, new_string, replace_all=False):
        return EditResult(error=PERMISSION_DENIED)

    def upload_files(self, files):
        return [FileUploadResponse(path=path, error=PERMISSION_DENIED) for path, _ in files]

    def download_files(self, paths):
        return [FileDownloadResponse(path=path, error=PERMISSION_DENIED) for path in paths]


class SandboxServiceBackend(UnroutedFiles, SandboxBackendProtocol):
    def __init__(self, *, context: BaseContext):
        self.context = context

    @property
    def id(self) -> str:
        return f"run:{self.context.run_id}"

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        try:
            result = await client.execute(self.context, command, timeout)
            return ExecuteResponse(**result)
        except Exception as exc:
            # 返回工具错误，避免工具重试中间件重放结果不明的命令。
            return ExecuteResponse(output=f"Sandbox execution unavailable ({type(exc).__name__}). Do not retry automatically.", exit_code=1)

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.aexecute(command, timeout=timeout))
        raise RuntimeError("Use aexecute inside an event loop")
