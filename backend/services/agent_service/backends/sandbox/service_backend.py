"""CompositeBackend 的命令入口。未路由的文件请求不能隐式执行 Shell。"""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar

from deepagents.backends.protocol import (
    PERMISSION_DENIED,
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

from backend.infrastructure.observability import log_identifier, logger
from backend.sandbox import client
from backend.services.agent_service.base_context import BaseContext

_command_call_id: ContextVar[str | None] = ContextVar("command_call_id", default=None)


@contextmanager
def command_log_context(tool_call_id: str | None):
    """后端协议只传命令和超时，按当前任务关联调用，避免并发命令串号。"""
    token = _command_call_id.set(tool_call_id)
    try:
        yield
    finally:
        _command_call_id.reset(token)


class SandboxServiceBackend(SandboxBackendProtocol):
    def __init__(self, *, context: BaseContext):
        self.context = context

    @property
    def id(self) -> str:
        return f"run:{self.context.run_id}"

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        error_type = None
        try:
            result = await client.execute(self.context, command, timeout)
            response = ExecuteResponse(**result)
        except Exception as exc:
            # 返回工具错误，避免工具重试中间件重放结果不明的命令。
            error_type = type(exc).__name__
            response = ExecuteResponse(output=f"Sandbox execution unavailable ({error_type}). Do not retry automatically.", exit_code=1)
        if response.exit_code not in (0, None):
            logger.warning(
                "agent.command run_id=%s thread_id=%s tool_call_id=%s tool=execute exit_code=%s reason=%s exception=%s",
                log_identifier(self.context.run_id), log_identifier(self.context.thread_id), log_identifier(_command_call_id.get()),
                response.exit_code, "sandbox_unavailable" if error_type else "nonzero_exit", log_identifier(error_type),
            )
        return response

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.aexecute(command, timeout=timeout))
        raise RuntimeError("Use aexecute inside an event loop")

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
