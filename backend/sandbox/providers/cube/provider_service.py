from __future__ import annotations

import asyncio
import hashlib
import json
import weakref
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from cubesandbox import Config as CubeConfig
from redis import Redis
from redis.exceptions import LockError

from backend.configs import config
from backend.sandbox.providers.base import LaunchGuard, host_paths
from backend.services.workspace_service import is_skill_view, validate_identity

from .cube_client import CubeClient

if TYPE_CHECKING:
    from .sandbox_backend import CubeSandboxBackend


def scope_identity(uid: str, thread_id: str, skill_root: str | Path | None = None, workdir: str | None = None) -> dict[str, str]:
    """保持旧用户实例标识，绑定了目录的会话只复用相同挂载的 VM。"""
    validate_identity(uid, thread_id)
    if workdir is not None:
        view = Path(skill_root).name if skill_root and is_skill_view(Path(skill_root), uid) else ""
        key = hashlib.sha256(f"{view}\0{workdir}".encode()).hexdigest()
        return {"app": "agent-stack", "scope": "workdir", "uid": uid, "workdir_view": key}
    if skill_root and is_skill_view(Path(skill_root), uid):
        return {"app": "agent-stack", "scope": "user-agent", "uid": uid, "skill_view": Path(skill_root).name}
    return {"app": "agent-stack", "scope": "user", "uid": uid}


def _scope_key(identity: dict[str, str]) -> str:
    if "workdir_view" in identity:
        return f"{identity['uid']}:workdir:{identity['workdir_view']}"
    return f"{identity['uid']}:{identity['skill_view']}" if "skill_view" in identity else identity["uid"]


def _mounts(uid: str, thread_id: str, skill_root: str | Path | None, workdir: str | None = None) -> str:
    workspace, skills = host_paths(config.cube_host_save_dir, uid, thread_id, skill_root, workdir=workdir)
    return json.dumps(
        [
            {"hostPath": workspace, "mountPath": "/workspace", "readOnly": False},
            {"hostPath": skills, "mountPath": "/skill", "readOnly": True},
        ],
        sort_keys=True,
    )


@dataclass
class SandboxState:
    key: str
    backend: CubeSandboxBackend
    mounts: str
    references: int = 1


class SandboxProviderService:
    """通过 Cube metadata 发现实例，跨进程按挂载范围互斥创建、执行和重建。"""

    def __init__(self, *, client: CubeClient | None = None, redis_client=None):
        sdk_config = CubeConfig(
            api_url=config.cube_api_url,
            api_key=config.cube_api_key or None,
            template_id=config.cube_template_id,
            proxy_node_ip=config.cube_proxy_node_ip,
            proxy_port=config.cube_proxy_port_http,
            sandbox_domain=config.cube_sandbox_domain,
            request_timeout=config.cube_request_timeout_seconds,
        )
        self._client = client or CubeClient(sdk_config, master_url=config.cube_master_url, node_id=config.cube_node_id)
        self._redis = redis_client or Redis.from_url(
            config.redis_url,
            socket_connect_timeout=5,
            socket_timeout=5,
            max_connections=config.redis_pool_max_connections,
        )
        self._lock = Lock()
        self._scope_locks = weakref.WeakValueDictionary()
        self._states: dict[str, SandboxState] = {}
        self._by_scope: dict[str, str] = {}
        self._closed = False

    def _scope_lock(self, key):
        with self._lock:
            if self._closed:
                raise RuntimeError("Sandbox provider is shut down")
            lock = self._scope_locks.get(key)
            if lock is None:
                lock = Lock()
                self._scope_locks[key] = lock
            return lock

    def _creation_lock(self, identity, *, blocking: bool = True):
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return self._redis.lock(
            f"sandbox:acquire:{digest}",
            timeout=max(config.cube_request_timeout_seconds * 4, config.sandbox_execute_timeout_seconds) + 60,
            blocking=blocking,
            blocking_timeout=config.cube_request_timeout_seconds,
        )

    def acquire(self, uid: str, thread_id: str, *, skill_root: str | Path | None = None, workdir: str | None = None, idle_timeout: int | None = None) -> str:
        """重新发现并连接远端，返回一个必须 release 的本地引用。"""
        from .sandbox_backend import CubeSandboxBackend

        identity = scope_identity(uid, thread_id, skill_root, workdir)
        if not self._client.config.template_id:
            raise ValueError("CUBE_TEMPLATE_ID is required before using sandbox tools")
        idle = min(idle_timeout, config.sandbox_idle_timeout_seconds) if idle_timeout is not None else config.sandbox_idle_timeout_seconds
        if idle <= config.sandbox_execute_timeout_seconds + 10:
            raise ValueError("Sandbox idle timeout must exceed the command deadline")
        key = _scope_key(identity)
        mounts = _mounts(uid, thread_id, skill_root, workdir)
        mounts_digest = hashlib.sha256(mounts.encode()).hexdigest()
        with self._scope_lock(key), self._creation_lock(identity) as lease:
            match = self._client.find(identity)
            data = None
            if match is not None:
                if match["metadata"].get("mounts_sha256") != mounts_digest:
                    raise RuntimeError("Existing Cube sandbox mounts differ; destroy it explicitly before changing paths")
                data = self._client.connect(match["sandboxID"], idle)
            if data is None:
                if not lease.owned():
                    raise RuntimeError("Sandbox creation lease expired")
                # CubeAPI moves host-mount into annotations and removes it from returned metadata.
                data = self._client.create(
                    {**identity, "host-mount": mounts, "mounts_sha256": mounts_digest},
                    idle,
                )
            if not lease.owned():
                raise RuntimeError("Sandbox creation lease expired; remote result must be rediscovered")
            sandbox_id = data.get("sandboxID")
            if not isinstance(sandbox_id, str) or not sandbox_id:
                raise RuntimeError("Cube returned no sandboxID")
            with self._lock:
                if self._closed:
                    raise RuntimeError("Sandbox provider is shut down")
                state = self._states.get(sandbox_id)
                if state is not None:
                    if state.key != key or state.mounts != mounts:
                        raise RuntimeError("Cube sandbox identity mismatch")
                    state.references += 1
                else:
                    backend = CubeSandboxBackend(
                        uid=uid,
                        thread_id=thread_id,
                        skill_root=skill_root,
                        workdir=workdir,
                        client=self._client.sandbox(data),
                        provider=self,
                    )
                    self._states[sandbox_id] = SandboxState(key, backend, mounts)
                self._by_scope[key] = sandbox_id
            return sandbox_id

    def user_environments(self, uid: str) -> list[dict]:
        """仅查询远端状态，不调用 connect，避免设置页唤醒实例。"""
        from .management import describe, owned_instances

        items = []
        for instance in owned_instances(self._client, uid):
            item = describe(self._client, instance)
            item["busy"] = self._creation_lock(instance.identity).locked()
            items.append(item)
        return items

    def manage_environment(self, uid: str, generation: str, action: str, idle: int, deadline: float) -> dict:
        """查询磁盘与删除都必须命中原实例，并与发现、创建和命令执行互斥。"""
        from .management import manage, owned_instances

        for instance in owned_instances(self._client, uid):
            if instance.generation != generation:
                continue
            try:
                with self._creation_lock(instance.identity, blocking=False) as lease:
                    if self.get(instance.sid) is not None or not lease.owned():
                        raise BlockingIOError("Sandbox is busy")
                    return manage(self._client, instance, action, idle, deadline)
            except LockError as exc:
                raise BlockingIOError("Sandbox is busy") from exc
        raise LookupError("Sandbox is no longer available")

    async def acquire_async(self, uid: str, thread_id: str, **kwargs) -> str:
        task = asyncio.create_task(asyncio.to_thread(self.acquire, uid, thread_id, **kwargs))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # to_thread 不会随等待者取消；完成后归还它取得的客户端引用。
            def cleanup(done):
                if not done.cancelled() and done.exception() is None:
                    self.release(done.result())

            task.add_done_callback(cleanup)
            raise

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
        workdir: str | None = None,
        idle_timeout: int | None = None,
        environment: dict[str, str] | None = None,
    ):
        sid = await self.acquire_async(uid, thread_id, skill_root=skill_root, workdir=workdir, idle_timeout=idle_timeout)
        try:
            backend = self.get(sid)
            if backend is None:
                raise RuntimeError("Sandbox connection was released")

            def execute_command():
                # 取消异步等待不代表 SDK 线程已退出。锁由执行线程持有，避免跨进程重建中断命令。
                with self._creation_lock(scope_identity(uid, thread_id, skill_root, workdir), blocking=False):
                    if environment:
                        return backend.execute(command, timeout=timeout, environment=environment)
                    return backend.execute(command, timeout=timeout)

            async def start(_guard: LaunchGuard):
                return await asyncio.to_thread(execute_command)

            yield start
        finally:
            self.release(sid)

    def get(self, sandbox_id: str) -> CubeSandboxBackend | None:
        with self._lock:
            state = self._states.get(sandbox_id)
            return state.backend if state else None

    @contextmanager
    def borrow(self, uid: str, thread_id: str, *, skill_root=None, workdir: str | None = None, sandbox_id: str | None = None):
        """工具执行期间保留引用，避免另一调用 release 关闭正在使用的 SDK。"""
        key = _scope_key(scope_identity(uid, thread_id, skill_root, workdir))
        mounts = _mounts(uid, thread_id, skill_root, workdir)
        with self._lock:
            if self._closed:
                raise RuntimeError("Sandbox provider is shut down")
            sid = sandbox_id or self._by_scope.get(key)
            state = self._states.get(sid) if sid else None
            if state is not None:
                if state.key != key or state.mounts != mounts:
                    raise RuntimeError("Cube sandbox identity mismatch")
                state.references += 1
        if sid is None or state is None:
            if sandbox_id:
                raise RuntimeError("Sandbox connection was released")
            sid = self.acquire(uid, thread_id, skill_root=skill_root, workdir=workdir)
        try:
            backend = self.get(sid)
            if backend is None:
                raise RuntimeError("Sandbox connection was released")
            with backend._operation_lock:
                yield backend._client
        finally:
            self.release(sid)

    def release(self, sandbox_id: str) -> bool:
        client = None
        with self._lock:
            state = self._states.get(sandbox_id)
            if state is None:
                return False
            state.references -= 1
            if state.references == 0:
                self._states.pop(sandbox_id)
                if self._by_scope.get(state.key) == sandbox_id:
                    self._by_scope.pop(state.key)
                client = state.backend._client
        if client is not None:
            client.close()
        return True

    def destroy(self, sandbox_id: str) -> bool:
        info = self._client.info(sandbox_id)
        if info is None:
            return False
        metadata = info.get("metadata", {})
        identity = scope_identity(metadata.get("uid"), metadata.get("thread_id", "destroy"))
        if metadata.get("scope") == "workdir":
            identity.update(scope="workdir", workdir_view=metadata["workdir_view"])
        elif metadata.get("scope") == "user-agent":
            identity.update(scope="user-agent", skill_view=metadata["skill_view"])
        elif metadata.get("scope") != "user":
            # 旧版会话实例仍可显式清理，不参与用户级实例发现。
            identity = {"app": "agent-stack", "uid": identity["uid"], "thread_id": metadata.get("thread_id")}
        if metadata.get("app") != identity["app"]:
            raise ValueError("Sandbox belongs to another application")
        with self._scope_lock(_scope_key(identity)), self._creation_lock(identity):
            self._client.delete(sandbox_id)
        return True

    async def destroy_async(self, sandbox_id: str) -> bool:
        return await asyncio.to_thread(self.destroy, sandbox_id)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        # 正在执行的工具保留自己的引用，最后一次 release 才关闭 SDK。
        self._client.close()
        self._redis.close()

    async def shutdown_async(self) -> None:
        await asyncio.to_thread(self.shutdown)
