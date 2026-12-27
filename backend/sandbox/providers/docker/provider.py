"""按 Run 发现和创建容器，每次领取的命令单独执行。"""

import asyncio
import hashlib
import os
import re
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database import get_session_maker
from backend.sandbox.providers.base import LaunchGuard, StartCommand, host_paths

from .client import DockerClient

SCOPE_LABEL = "agent-stack.sandbox"
RUN_LABEL = "agent-stack.run_id"
OWNER_LABEL = "agent-stack.execution"
_RUN_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_NAME_PREFIX = "agent-stack-run-"


class DockerCapacityError(RuntimeError):
    """已达到 Docker 容器或命令并发上限。"""


def execution_label(owner: str) -> str:
    return hashlib.sha256(owner.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class DockerLaunch:
    container_id: str
    start: StartCommand

    async def __call__(self, guard: LaunchGuard):
        return await self.start(guard)


class DockerProvider:
    def __init__(self, *, client: DockerClient | None = None):
        self.image = config.sandbox_docker_image.strip()
        if not self.image or not Path(config.sandbox_docker_socket).is_absolute():
            raise ValueError("Docker requires an image and an absolute socket path")
        self.host_dir = config.sandbox_docker_host_save_dir or str(Path(config.save_dir).resolve())
        self.client = client or DockerClient(config.sandbox_docker_socket)
        self._local_creation_lock = asyncio.Lock()

    @asynccontextmanager
    async def _creation_slot(self, db: AsyncSession | None):
        """在 Run 锁之后、Docker 清点之前加锁。保护范围只覆盖首次创建。"""
        if db is None:
            # 本地独立客户端没有数据库事务。沙箱服务始终传入持有 Run 锁的会话。
            async with self._local_creation_lock:
                yield
            return
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('agent-stack:docker-capacity', 0))"))
        yield

    async def _check_capacity(self, run_count: int) -> None:
        """探测容器同样占用容量。在创建锁内回收启动前崩溃遗留的探测容器。"""
        for row in await self.client.list_containers([f"{SCOPE_LABEL}=env-probe"]):
            if row.get("State") == "created":
                await self.client.remove(row["Id"])
            else:
                run_count += 1
        if run_count >= config.sandbox_container_max_containers:
            raise DockerCapacityError("Docker 容器数量已达上限，请稍后重试")

    async def probe(self, command_id: str, command: str, timeout: int, env: dict[str, str]):
        """验证无需 Run 或宿主挂载。服务异常退出时，短命容器仍会自行退出并删除。"""
        spec = self._spec("", "", command_id, "env-probe")
        spec["Labels"] = {SCOPE_LABEL: "env-probe"}
        spec["HostConfig"].update(Mounts=[], AutoRemove=True)
        spec["Cmd"] = [str(timeout + 15)]
        cid = None
        try:
            async with get_session_maker().begin() as db, self._creation_slot(db):
                await self._check_capacity(len(await self.run_containers()))
                cid = await self.client.create(f"agent-stack-env-{command_id}", spec)
                if cid is None:
                    raise RuntimeError("Environment probe already exists")
                await self.client.start(cid)
            return await self.client.execute(cid, ["/bin/bash", "-lc", command], timeout, guard=nullcontext(), environment=env)
        finally:
            if cid:
                await self.client.remove(cid)

    def _spec(self, workspace: str, skills: str, run_id: str, owner: str) -> dict:
        return {
            "Image": self.image,
            "Labels": {SCOPE_LABEL: "run", RUN_LABEL: run_id, OWNER_LABEL: execution_label(owner)},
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

    async def _find_or_create(self, run_id: str, workspace: str, skills: str, owner: str, expected_id: str | None, db: AsyncSession | None) -> tuple[str, bool]:
        name = f"{_NAME_PREFIX}{run_id}"
        info = await self.client.inspect(name)
        if expected_id is not None and (info is None or info["Id"] != expected_id):
            raise RuntimeError("Docker sandbox changed; rebuild the idle instance first")
        if info is None:
            # 加锁前的快照可能过期。新建、已停止、等待回收的受管容器都占用名额。
            async with self._creation_slot(db):
                containers = await self.run_containers()
                if run_id not in containers:
                    await self._check_capacity(len(containers))
                    cid = await self.client.create(name, self._spec(workspace, skills, run_id, owner))
                    if cid is not None:
                        return cid, True
                info = await self.client.inspect(name)
        if info is None:
            raise RuntimeError("Conflicting Docker container disappeared")
        labels = info["Config"].get("Labels") or {}
        if info["Name"] != f"/{name}" or labels.get(SCOPE_LABEL) != "run" or labels.get(RUN_LABEL) != run_id:
            raise RuntimeError("Docker sandbox identity mismatch")
        if labels.get(OWNER_LABEL) != execution_label(owner):
            raise RuntimeError("Docker sandbox belongs to a different execution")
        mounts = {m["Destination"]: (m["Source"], m["RW"]) for m in info["Mounts"] if m["Type"] == "bind"}
        if mounts != {"/workspace": (workspace, True), "/skill": (skills, False)}:
            raise RuntimeError("Docker sandbox mounts differ for this Run")
        status = info["State"]["Status"]
        if status not in {"created", "running"}:
            raise RuntimeError("Docker Run sandbox stopped")
        return info["Id"], status == "created"

    @asynccontextmanager
    async def prepare(
        self,
        uid: str,
        thread_id: str,
        *,
        run_id: str,
        skill_root: Path,
        command: str,
        timeout: int,
        environment: dict[str, str] | None = None,
        owner: str = "",
        expected_id: str | None = None,
        command_id: str = "",
        db: AsyncSession | None = None,
        workdir: str | None = None,
    ):
        if not owner.strip():
            raise ValueError("Docker requires an execution owner")
        if timeout <= 0 or not command.strip() or not re.fullmatch(r"[a-f0-9]{32}", command_id):
            raise ValueError("Invalid command or timeout")
        if not _RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid Docker Run ID")
        workspace, skills = host_paths(self.host_dir, uid, thread_id, skill_root, workdir=workdir)
        cid, needs_start = await self._find_or_create(run_id, workspace, skills, owner, expected_id, db)

        async def start_command(guard: LaunchGuard):
            from .commands import command_args

            if needs_start:
                await self.client.start(cid)
            args = command_args(command_id, command, timeout)
            return await self.client.execute(cid, args, timeout, guard=guard, acknowledgement=command_id.encode("ascii"), environment=environment)

        yield DockerLaunch(cid, start_command)

    async def run_containers(self, run_id: str | None = None) -> dict[str, str]:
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
                containers[rid] = row["Id"]
        return containers

    async def inspect_owned(self, run_id: str, container_id: str | None, owner: str | None) -> dict | None:
        if not _RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid Docker Run ID")
        name = f"{_NAME_PREFIX}{run_id}"
        info = await self.client.inspect(container_id or name)
        if info is not None:
            labels = info["Config"].get("Labels") or {}
            if (
                info["Name"] != f"/{name}"
                or labels.get(SCOPE_LABEL) != "run"
                or labels.get(RUN_LABEL) != run_id
                or (container_id is not None and info["Id"] != container_id)
                or (owner is not None and labels.get(OWNER_LABEL) != execution_label(owner))
            ):
                raise RuntimeError("Docker sandbox identity mismatch")
        return info

    async def release(self, run_id: str, *, container_id: str | None = None, owner: str | None = None) -> None:
        """删除锁内核对过的物理实例。无法确认消失时保留数据库清理责任。"""
        info = await self.inspect_owned(run_id, container_id, owner)
        if info is not None:
            await self.client.remove(info["Id"])
            if await self.client.inspect(info["Id"]) is not None:
                raise RuntimeError("Docker sandbox still present after release")
        if await self.run_containers(run_id):
            raise RuntimeError("Docker sandbox replacement detected during release")

    async def shutdown_async(self) -> None:
        await self.client.close()
