from __future__ import annotations

import asyncio
import hashlib
import json
import weakref
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from cubesandbox import Config as CubeConfig
from redis import Redis

from backend.configs import config
from backend.database.repositories.turn_repository import SandboxScope
from backend.sandbox.providers.base import LaunchGuard, host_paths
from backend.workspace.paths import validate_identity

from .cube_client import CubeClient

if TYPE_CHECKING:
    from .sandbox_backend import CubeSandboxBackend


def scope_identity(uid: str, thread_id: str) -> dict[str, str]:
    """校验调用者与会话路径段；VM 按用户发现。"""
    validate_identity(uid, thread_id)
    return {"app": "agent-stack", "scope": "user", "uid": uid}


def _turn_identity(scope: SandboxScope) -> dict[str, str]:
    return {"app": "agent-stack", "scope": "turn", "uid": scope.uid, "turn_id": scope.turn_id, "owner_id": scope.owner_id}


def _mounts(uid: str, thread_id: str, skill_root: str | Path | None) -> str:
    workspace, skills = host_paths(config.cube_host_save_dir, uid, thread_id, skill_root)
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
    """ARQ 命令使用独立 Turn 实例，旧的用户级实例不参与自动回收。"""

    backend = "cube"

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

    def _creation_lock(self, identity):
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return self._redis.lock(
            f"sandbox:acquire:{digest}",
            timeout=config.cube_request_timeout_seconds * 4 + 60,
            blocking_timeout=config.cube_request_timeout_seconds,
        )

    def acquire(self, uid: str, thread_id: str, *, skill_root: str | Path | None = None, scope: SandboxScope | None = None) -> str:
        """重新发现并连接远端，返回一个必须 release 的本地引用。"""
        from .sandbox_backend import CubeSandboxBackend

        identity = scope_identity(uid, thread_id)
        if scope is not None:
            if scope.uid != uid:
                raise PermissionError("Invalid Cube owner")
            identity = _turn_identity(scope)
        if not self._client.config.template_id:
            raise ValueError("CUBE_TEMPLATE_ID is required before using sandbox tools")
        if config.sandbox_idle_timeout_seconds <= config.sandbox_execute_timeout_seconds + 10:
            raise ValueError("Sandbox idle timeout must exceed the command deadline")
        key = uid if scope is None else f"{uid}:{scope.owner_id}"
        mounts = _mounts(uid, thread_id, skill_root)
        mounts_digest = hashlib.sha256(mounts.encode()).hexdigest()
        with self._scope_lock(key), self._creation_lock(identity) as lease:
            match = self._client.find(identity)
            data = None
            if match is not None:
                if match["metadata"].get("mounts_sha256") != mounts_digest:
                    raise RuntimeError("Existing Cube sandbox mounts differ; destroy it explicitly before changing paths")
                data = self._client.connect(match["sandboxID"], config.sandbox_idle_timeout_seconds)
            if data is None:
                if not lease.owned():
                    raise RuntimeError("Sandbox creation lease expired")
                # CubeAPI moves host-mount into annotations and removes it from returned metadata.
                data = self._client.create(
                    {**identity, "host-mount": mounts, "mounts_sha256": mounts_digest},
                    config.sandbox_idle_timeout_seconds,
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
                        client=self._client.sandbox(data),
                        provider=self,
                    )
                    self._states[sandbox_id] = SandboxState(key, backend, mounts)
                self._by_scope[key] = sandbox_id
            return sandbox_id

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
    async def prepare(self, uid: str, thread_id: str, *, scope: SandboxScope, skill_root: Path, command: str, timeout: int):
        sid = await self.acquire_async(uid, thread_id, skill_root=skill_root, scope=scope)
        try:
            backend = self.get(sid)
            if backend is None:
                raise RuntimeError("Sandbox connection was released")

            async def start(guard: LaunchGuard):
                # 同步 SDK 没有独立启动握手。只在提交到线程池时持锁。
                async with guard:
                    execute = partial(backend.execute, command, timeout=timeout)
                    future = asyncio.get_running_loop().run_in_executor(None, execute)
                return await future

            yield start
        finally:
            self.release(sid)

    def get(self, sandbox_id: str) -> CubeSandboxBackend | None:
        with self._lock:
            state = self._states.get(sandbox_id)
            return state.backend if state else None

    @contextmanager
    def borrow(self, uid: str, thread_id: str, *, skill_root=None, sandbox_id: str | None = None):
        """工具执行期间保留引用，避免另一调用 release 关闭正在使用的 SDK。"""
        mounts = _mounts(uid, thread_id, skill_root)
        with self._lock:
            if self._closed:
                raise RuntimeError("Sandbox provider is shut down")
            sid = sandbox_id or self._by_scope.get(uid)
            state = self._states.get(sid) if sid else None
            if state is not None:
                if state.key.split(":", 1)[0] != uid or state.mounts != mounts:
                    raise RuntimeError("Cube sandbox identity mismatch")
                state.references += 1
        if sid is None or state is None:
            if sandbox_id:
                raise RuntimeError("Sandbox connection was released")
            sid = self.acquire(uid, thread_id, skill_root=skill_root)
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

    async def inventory(self) -> set[str]:
        rows = await asyncio.to_thread(self._client.inventory)
        return {labels["owner_id"] for row in rows if (labels := row.get("labels")) and labels.get("app") == "agent-stack" and labels.get("scope") == "turn" and isinstance(labels.get("owner_id"), str)}

    async def release_scope(self, scope: SandboxScope) -> None:
        def remove():
            identity = _turn_identity(scope)
            # 只删除完全匹配的实例。不能等待运行中命令持有的 _operation_lock。
            with self._scope_lock(f"{scope.uid}:{scope.owner_id}"):
                match = self._client.find(identity)
                if match is not None:
                    self._client.delete(match["sandboxID"])
                    if self._client.find(identity) is not None:
                        raise RuntimeError("Cube sandbox removal is still pending")

        await asyncio.to_thread(remove)

    def destroy(self, sandbox_id: str) -> bool:
        info = self._client.info(sandbox_id)
        if info is None:
            return False
        metadata = info.get("metadata", {})
        identity = scope_identity(metadata.get("uid"), metadata.get("thread_id", "destroy"))
        if metadata.get("scope") != "user":
            # 旧版会话实例仍可显式清理，不参与用户级实例发现。
            identity = {"app": "agent-stack", "uid": identity["uid"], "thread_id": metadata.get("thread_id")}
        if metadata.get("app") != identity["app"]:
            raise ValueError("Sandbox belongs to another application")
        with self._scope_lock(identity["uid"]), self._creation_lock(identity):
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
