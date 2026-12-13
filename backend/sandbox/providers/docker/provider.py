"""主 Run 与 resume 共用 Turn 容器，子 Agent 使用独立容器。"""

import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from backend.configs import config
from backend.database.repositories.turn_repository import SandboxScope
from backend.sandbox.providers.base import LaunchGuard, host_paths
from backend.sandbox.transport import MAX_OUTPUT_BYTES

from .client import DockerClient

SCOPE_LABEL = "agent-stack.sandbox"
RUN_LABEL = "agent-stack.run_id"  # 保留既有定位方式，值为拥有容器的首个 Run
TURN_LABEL = "agent-stack.turn_id"
_RUN_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_NAME_PREFIX = "agent-stack-run-"

# 在 exec 的输出流上保留一个额外字节判断截断。排空管道，避免 SIGPIPE 改变命令结果。
_BOUNDED_COMMAND = f'/bin/bash -lc "$1" 2>&1 | {{ head -c {MAX_OUTPUT_BYTES + 1} && cat >/dev/null; }}; exit "${{PIPESTATUS[0]}}"'


class DockerProvider:
    backend = "docker"

    def __init__(self, *, client: DockerClient | None = None):
        self.image = config.sandbox_docker_image.strip()
        if not self.image or not Path(config.sandbox_docker_socket).is_absolute():
            raise ValueError("Docker requires an image and an absolute socket path")
        self.host_dir = config.sandbox_docker_host_save_dir or str(Path(config.save_dir).resolve())
        self.client = client or DockerClient(config.sandbox_docker_socket)

    def _spec(self, workspace: str, skills: str, scope: SandboxScope) -> dict:
        return {
            "Image": self.image,
            "Labels": {SCOPE_LABEL: "run", RUN_LABEL: scope.owner_id, TURN_LABEL: scope.turn_id},
            "WorkingDir": "/workspace",
            "User": f"{os.geteuid()}:{os.getegid()}",
            "Env": ["HOME=/tmp"],
            "Entrypoint": ["/bin/sleep"],
            "Cmd": ["infinity"],
            "HostConfig": {
                "Init": True,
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

    async def _find_or_create(self, scope: SandboxScope, workspace: str, skills: str) -> tuple[str, bool]:
        run_id = scope.owner_id
        name = f"{_NAME_PREFIX}{run_id}"
        info = await self.client.inspect(name)
        if info is None:
            cid = await self.client.create(name, self._spec(workspace, skills, scope))
            if cid is not None:
                return cid, True
            info = await self.client.inspect(name)
        if info is None:
            raise RuntimeError("Conflicting Docker container disappeared")
        labels = info["Config"].get("Labels") or {}
        if info["Name"] != f"/{name}" or labels.get(SCOPE_LABEL) != "run" or labels.get(RUN_LABEL) != run_id or labels.get(TURN_LABEL, scope.turn_id) != scope.turn_id:
            raise RuntimeError("Docker sandbox identity mismatch")
        mounts = {m["Destination"]: (m["Source"], m["RW"]) for m in info["Mounts"] if m["Type"] == "bind"}
        if mounts != {"/workspace": (workspace, True), "/skill": (skills, False)}:
            raise RuntimeError("Docker sandbox mounts differ for this Run")
        status = info["State"]["Status"]
        if status not in {"created", "running"}:
            raise RuntimeError("Docker Run sandbox stopped")
        return info["Id"], status == "created"

    @asynccontextmanager
    async def prepare(self, uid: str, thread_id: str, *, scope: SandboxScope, skill_root: Path, command: str, timeout: int):
        if timeout <= 0 or not command.strip():
            raise ValueError("Invalid command or timeout")
        if not _RUN_ID.fullmatch(scope.owner_id) or not _RUN_ID.fullmatch(scope.turn_id):
            raise ValueError("Invalid Docker Run ID")
        workspace, skills = host_paths(self.host_dir, uid, thread_id, skill_root)
        cid, needs_start = await self._find_or_create(scope, workspace, skills)

        async def start_command(guard: LaunchGuard):
            if needs_start:
                await self.client.start(cid)
            args = [
                "/usr/bin/timeout",
                "--signal=TERM",
                "--kill-after=5s",
                f"{timeout}s",
                "/bin/bash",
                "-c",
                _BOUNDED_COMMAND,
                "sandbox",
                command,
            ]
            return await self.client.execute(cid, args, timeout, guard=guard)

        yield start_command

    async def run_containers(self, run_id: str | None = None, *, turn_id: str | None = None) -> dict[str, str]:
        """只返回本服务命名且带有 Run 标签的实例，包括未启动和已退出的容器。"""
        labels = [f"{SCOPE_LABEL}=run", f"{RUN_LABEL}={run_id}" if run_id is not None else RUN_LABEL]
        rows = await self.client.list_containers(labels)
        containers = {}
        for row in rows:
            tags = row.get("Labels") or {}
            rid = tags.get(RUN_LABEL)
            if not isinstance(rid, str) or not _RUN_ID.fullmatch(rid):
                continue
            if tags.get(SCOPE_LABEL) != "run" or (run_id is not None and rid != run_id):
                continue
            if f"/{_NAME_PREFIX}{rid}" in row["Names"]:
                if turn_id is not None and tags.get(TURN_LABEL, turn_id) != turn_id:
                    raise RuntimeError("Docker sandbox Turn mismatch")
                containers[rid] = row["Id"]
        return containers

    async def inventory(self) -> set[str]:
        return set(await self.run_containers())

    async def release_scope(self, scope: SandboxScope) -> None:
        cid = (await self.run_containers(scope.owner_id, turn_id=scope.turn_id)).get(scope.owner_id)
        if cid is not None:
            await self.client.remove(cid)

    async def shutdown_async(self) -> None:
        await self.client.close()
