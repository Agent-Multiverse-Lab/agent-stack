"""只接受本应用、当前用户的已知挂载范围，控制面元数据不进入 API。"""

import hashlib
import time
from collections.abc import Iterator
from dataclasses import dataclass

from cubesandbox import SandboxInfo

from backend.configs import config
from backend.services.workspace_service.paths import validate_identity

from .cube_client import CubeClient


@dataclass(frozen=True)
class Instance:
    sid: str
    identity: dict[str, str]
    digest: str

    @property
    def generation(self) -> str:
        return hashlib.sha256(f"{self.sid}\0{self.digest}".encode()).hexdigest()


def owned_instances(client: CubeClient, uid: str) -> Iterator[Instance]:
    validate_identity(uid, "settings")
    for row in client.inventory():
        labels = row.get("labels") or {}
        if labels.get("app") != "agent-stack" or labels.get("uid") != uid:
            continue
        scope = labels.get("scope")
        if scope not in ("user", "user-agent", "workdir"):
            continue
        identity = {"app": "agent-stack", "uid": uid, "scope": scope}
        if scope != "user":
            key = "workdir_view" if scope == "workdir" else "skill_view"
            identity[key] = labels[key]
        sid, digest = row.get("sandbox_id"), labels.get("mounts_sha256")
        if not isinstance(sid, str) or not sid or not isinstance(digest, str) or not digest:
            raise RuntimeError("Incomplete Cube identity")
        yield Instance(sid, identity, digest)


def describe(client: CubeClient, instance: Instance) -> dict:
    info = client.info(instance.sid)
    labels = {**instance.identity, "mounts_sha256": instance.digest}
    if not info or info.get("sandboxID") != instance.sid or not all(info.get("metadata", {}).get(k) == v for k, v in labels.items()):
        raise LookupError("Cube identity changed")
    state = str(info.get("state")).lower()
    end = SandboxInfo.from_dict(info).end_at if state == "running" else None
    return {
        "idle_seconds_left": max(0, int(end.timestamp() - time.time())) if end else None,
        "generation": instance.generation,
        "scope": instance.identity["scope"],
        "state": state if state in {"running", "paused", "creating", "pausing", "resuming", "failed"} else "unknown",
    }


def manage(client: CubeClient, instance: Instance, action: str, idle: int, deadline: float) -> dict:
    """锁内重新确认节点清单与实例归属；重建沿用下一条命令按需创建的约定。"""
    match = client.find(instance.identity)
    if not match or match["sandboxID"] != instance.sid:
        raise LookupError("Sandbox replaced")
    state = describe(client, instance)["state"]
    if time.time() >= deadline or state not in {"running", "paused", "failed"}:
        raise BlockingIOError("Sandbox is busy")
    if action == "rebuild":
        client.delete(instance.sid)
        return {"released": True}
    if action != "disk" or state == "failed" or not config.sandbox_execute_timeout_seconds + 10 < idle <= config.sandbox_idle_timeout_seconds:
        raise ValueError("Invalid disk request")

    data = client.connect(instance.sid, idle)
    if not data or data.get("sandboxID") != instance.sid:
        raise LookupError("Sandbox replaced")
    sandbox = client.sandbox(data)
    try:
        # 固定查询虚拟机系统盘。用户无法指定命令、目录或凭据。
        timeout = min(10, config.sandbox_execute_timeout_seconds)
        result = sandbox.commands.run(f"/usr/bin/timeout {timeout}s /usr/bin/df -B1 --output=size,used,avail /home", cwd="/", timeout=timeout + 5)
        if result.exit_code or len(result.stdout) > 256:
            raise RuntimeError("Disk query failed")
        total, used, available = map(int, result.stdout.splitlines()[-1].split())
        if total <= 0 or min(used, available) < 0 or used + available > total:
            raise ValueError("Invalid disk usage")
        return {"used_bytes": used, "available_bytes": available}
    finally:
        sandbox.close()
