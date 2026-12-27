"""本机 Docker Engine 的最小命令接口。只使用已在宿主机准备好的镜像。"""

import asyncio
import json
import re
import struct
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack

import httpx
from deepagents.backends.protocol import ExecuteResponse

from backend.sandbox.environment import validate_environment
from backend.sandbox.providers.base import LaunchGuard
from backend.sandbox.transport import MAX_OUTPUT_BYTES


def _docker_id(payload: dict) -> str:
    value = payload.get("Id") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Invalid Docker object ID")
    return value


async def _read_logs(chunks: AsyncIterator[bytes], acknowledgement: bytes = b"") -> tuple[str, bool]:
    # 非 TTY 输出由 stdout/stderr 共享，8 字节帧头和 UTF-8 字符都可能跨 HTTP 分块。
    limit = MAX_OUTPUT_BYTES + 1 + len(acknowledgement)
    output = bytearray()
    header = bytearray()
    remaining = 0
    async for chunk in chunks:
        view = memoryview(chunk)
        while view:
            if not remaining:
                n = min(8 - len(header), len(view))
                header.extend(view[:n])
                view = view[n:]
                if len(header) < 8:
                    break
                stream, remaining = struct.unpack(">B3xI", header)
                header.clear()
                if stream not in (1, 2):
                    raise ValueError("Invalid Docker log stream")
            n = min(remaining, len(view))
            output.extend(view[: min(n, limit - len(output))])
            remaining -= n
            view = view[n:]
    if remaining or header:
        raise ValueError("Incomplete Docker log frame")
    if not output.startswith(acknowledgement):
        raise RuntimeError("Missing Docker command cleanup acknowledgement")
    del output[: len(acknowledgement)]
    if len(output) > MAX_OUTPUT_BYTES:
        return output[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore"), True
    return output.decode("utf-8", errors="replace"), False


class DockerClient:
    def __init__(self, socket: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(
            base_url="http://docker/v1.45/",
            transport=transport or httpx.AsyncHTTPTransport(uds=socket),
            timeout=5,
            trust_env=False,
        )

    async def inspect(self, name: str) -> dict | None:
        response = await self.http.get(f"containers/{name}/json")
        if response.status_code == 404:
            return None
        data = response.raise_for_status().json()
        _docker_id(data)
        return data

    async def list_containers(self, labels: list[str]) -> list[dict]:
        params = {"all": "1", "filters": json.dumps({"label": labels})}
        response = await self.http.get("containers/json", params=params)
        rows = response.raise_for_status().json()
        for row in rows:
            _docker_id(row)
        return rows

    async def create(self, name: str, spec: dict) -> str | None:
        response = await self.http.post("containers/create", params={"name": name}, json=spec)
        if response.status_code == 409:
            return None  # 由调用方重新检查同名实例的身份。
        return _docker_id(response.raise_for_status().json())

    async def start(self, cid: str) -> None:
        response = await self.http.post(f"containers/{cid}/start")
        if response.status_code != 304:  # 另一个调用已启动同一实例。
            response.raise_for_status()

    async def execute(self, cid: str, args: list[str], timeout: int, *, guard: LaunchGuard, acknowledgement: bytes = b"", environment: dict[str, str] | None = None) -> ExecuteResponse:
        # 容器内监督器约束命令执行时间。即使连接断开也不重放可能已经启动的 exec。
        async with asyncio.timeout(timeout + 8):
            spec = {"AttachStdout": True, "AttachStderr": True, "Tty": False, "WorkingDir": "/workspace", "Cmd": args}
            if environment:
                validate_environment(environment)
                spec["Env"] = [f"{key}={value}" for key, value in environment.items()]
            response = await self.http.post(f"containers/{cid}/exec", json=spec)
            exec_id = _docker_id(response.raise_for_status().json())
            async with AsyncExitStack() as stack:
                # 创建 exec 只登记命令。进入保护区后才允许请求 Docker 启动进程。
                async with asyncio.timeout(5), guard:
                    stream = await stack.enter_async_context(self.http.stream("POST", f"exec/{exec_id}/start", json={"Detach": False, "Tty": False}, timeout=timeout + 7))
                    stream.raise_for_status()
                output, truncated = await _read_logs(stream.aiter_bytes(), acknowledgement)
            while True:
                response = await self.http.get(f"exec/{exec_id}/json")
                status = response.raise_for_status().json()
                if not status["Running"]:
                    exit_code = status.get("ExitCode")
                    if not isinstance(exit_code, int):
                        raise ValueError("Docker exec returned no exit code")
                    return ExecuteResponse(output=output, exit_code=exit_code, truncated=truncated)
                await asyncio.sleep(0.05)

    async def remove(self, cid: str) -> None:
        response = await self.http.delete(f"containers/{cid}", params={"force": 1, "v": 1})
        if response.status_code != 404:
            response.raise_for_status()

    async def close(self) -> None:
        await self.http.aclose()
