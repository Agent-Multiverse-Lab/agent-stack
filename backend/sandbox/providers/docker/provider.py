"""按命令准备一个未启动的容器，仅在服务领取请求后启动。"""

import asyncio
import os
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from uuid import uuid4

from backend.configs import config
from backend.sandbox.providers.base import host_paths
from backend.sandbox.transport import MAX_OUTPUT_BYTES

from .client import DockerClient

# 在日志驱动前限制输出，额外保留一个字节供截断判断。继续排空管道，避免 SIGPIPE 改变命令结果。
_BOUNDED_COMMAND = f'/bin/bash -lc "$1" 2>&1 | {{ head -c {MAX_OUTPUT_BYTES + 1} && cat >/dev/null; }}; exit "${{PIPESTATUS[0]}}"'


class DockerProvider:
    def __init__(self, *, client: DockerClient | None = None):
        self.image = config.sandbox_docker_image.strip()
        if not self.image or not Path(config.sandbox_docker_socket).is_absolute():
            raise ValueError("Docker requires an image and an absolute socket path")
        self.host_dir = config.sandbox_docker_host_save_dir or str(Path(config.save_dir).resolve())
        self.client = client or DockerClient(config.sandbox_docker_socket)

    def _spec(self, workspace: str, skills: str, command: str, timeout: int) -> dict:
        return {
            "Image": self.image,
            "Labels": {"agent-stack.sandbox": "command"},
            "WorkingDir": "/workspace",
            "User": f"{os.geteuid()}:{os.getegid()}",
            "Env": ["HOME=/tmp"],
            "Entrypoint": ["/usr/bin/timeout"],
            "Cmd": ["--signal=TERM", "--kill-after=5s", f"{timeout}s", "/bin/bash", "-c", _BOUNDED_COMMAND, "sandbox", command],
            "HostConfig": {
                "Mounts": [
                    {"Type": "bind", "Source": workspace, "Target": "/workspace", "ReadOnly": False, "BindOptions": {"NonRecursive": True}},
                    {"Type": "bind", "Source": skills, "Target": "/skill", "ReadOnly": True, "BindOptions": {"NonRecursive": True}},
                ],
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Tmpfs": {"/tmp": "rw,nosuid,nodev,size=64m,mode=1777"},
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges"],
                "PidsLimit": 128,
                "Memory": 512 * 1024 * 1024,
                "NanoCpus": 1_000_000_000,
                "LogConfig": {"Type": "json-file", "Config": {"max-size": "16m", "max-file": "1"}},
            },
        }

    @asynccontextmanager
    async def prepare(self, uid: str, thread_id: str, *, skill_root: Path, command: str, timeout: int):
        if timeout <= 0 or not command.strip():
            raise ValueError("Invalid command or timeout")
        workspace, skills = host_paths(self.host_dir, uid, thread_id, skill_root)
        name = f"agent-stack-cmd-{uuid4().hex}"
        spec = self._spec(workspace, skills, command, timeout)
        creating = asyncio.create_task(self.client.create(name, spec))
        try:
            cid = await asyncio.shield(creating)
        except asyncio.CancelledError:
            # 等待正在进行的 create 返回，只回收本次创建的实例并保留取消语义。
            try:
                cid = await creating
            except Exception:
                pass  # 创建结果不明时，客户端已按本次请求的随机名尝试清理。
            else:
                await self.client.remove(cid)
            raise
        try:
            yield partial(self.client.run, cid, timeout)
        finally:
            await self.client.remove(cid)

    async def shutdown_async(self) -> None:
        await self.client.close()
