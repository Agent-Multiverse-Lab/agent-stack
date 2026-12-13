"""命令准备和启动分开，便于服务在两者之间复查租约并领取请求。"""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path, PurePosixPath
from typing import Protocol

from deepagents.backends.protocol import ExecuteResponse

from backend.configs import config
from backend.database.repositories.turn_repository import SandboxScope
from backend.workspace.paths import ensure_workspace, workspace_paths

# 领取后还需异步准备的后端，在最后一次启动请求期间进入此保护区。
LaunchGuard = AbstractAsyncContextManager[None]
StartCommand = Callable[[LaunchGuard], Awaitable[ExecuteResponse]]


class SandboxProvider(Protocol):
    backend: str

    async def inventory(self) -> set[str]: ...

    async def release_scope(self, scope: SandboxScope) -> None: ...

    def prepare(self, uid: str, thread_id: str, *, scope: SandboxScope, skill_root: Path, command: str, timeout: int) -> AbstractAsyncContextManager[StartCommand]: ...

    async def shutdown_async(self) -> None: ...


def host_paths(host_dir: str, uid: str, thread_id: str, skill_root: str | Path | None) -> tuple[str, str]:
    """将共享目录映射到执行节点，保持用户目录与技能子目录的边界。"""
    host = PurePosixPath(host_dir)
    if not host.is_absolute() or ".." in host.parts or "\\" in str(host):
        raise ValueError("Sandbox host save directory must be an absolute Linux path")
    workspace, skills = workspace_paths(uid, thread_id, skill_root)
    ensure_workspace(uid, thread_id)
    skills.mkdir(parents=True, exist_ok=True)
    root = Path(config.save_dir).resolve()
    return str(host / workspace.relative_to(root)), str(host / skills.relative_to(root))
