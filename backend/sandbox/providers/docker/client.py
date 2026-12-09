"""本机 Docker Engine 的最小命令接口。只使用已在宿主机准备好的镜像。"""

import asyncio
import logging
import re
import struct
from collections.abc import AsyncIterator

import httpx
from deepagents.backends.protocol import ExecuteResponse

from backend.sandbox.transport import MAX_OUTPUT_BYTES

logger = logging.getLogger(__name__)


async def _read_logs(chunks: AsyncIterator[bytes]) -> tuple[str, bool]:
    # 非 TTY 输出由 stdout/stderr 共享，8 字节帧头和 UTF-8 字符都可能跨 HTTP 分块。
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
            n = min(remaining, len(view), MAX_OUTPUT_BYTES + 1 - len(output))
            output.extend(view[:n])
            if len(output) > MAX_OUTPUT_BYTES:
                return output[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore"), True
            remaining -= n
            view = view[n:]
    if remaining or header:
        raise ValueError("Incomplete Docker log frame")
    return output.decode("utf-8", errors="replace"), False


class DockerClient:
    def __init__(self, socket: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(
            base_url="http://docker/v1.45/",
            transport=transport or httpx.AsyncHTTPTransport(uds=socket),
            timeout=5,
            trust_env=False,
        )

    async def create(self, name: str, spec: dict) -> str:
        try:
            response = await self.http.post("containers/create", params={"name": name}, json=spec)
            payload = response.raise_for_status().json()
            cid = payload.get("Id") if isinstance(payload, dict) else None
            if not isinstance(cid, str) or not re.fullmatch(r"[a-f0-9]{64}", cid):
                raise ValueError("Invalid Docker container ID")
            return cid
        except (httpx.TransportError, ValueError):
            # 创建结果不明时通过此次请求的随机名回收。明确被拒绝（如 409）时不删除。
            await self.remove(name)
            raise

    async def run(self, cid: str, timeout: int) -> ExecuteResponse:
        # 容器内 timeout 负责正常终止。守护进程未及时返回时，由调用方强制删除容器。
        async with asyncio.timeout(timeout + 8):
            (await self.http.post(f"containers/{cid}/start")).raise_for_status()
            response = await self.http.post(f"containers/{cid}/wait", timeout=timeout + 7)
            status = response.raise_for_status().json()
            if status.get("Error"):
                raise RuntimeError("Docker command failed")
            async with self.http.stream("GET", f"containers/{cid}/logs", params={"stdout": 1, "stderr": 1}) as logs:
                logs.raise_for_status()
                output, truncated = await _read_logs(logs.aiter_bytes())
            return ExecuteResponse(output=output, exit_code=status["StatusCode"], truncated=truncated)

    async def remove(self, cid: str) -> None:
        try:
            async with asyncio.timeout(5):
                response = await self.http.delete(f"containers/{cid}", params={"force": 1, "v": 1})
                if response.status_code != 404:
                    response.raise_for_status()
        except (httpx.HTTPError, TimeoutError) as exc:
            # 不用清理错误覆盖已知的命令结果，避免调用方因误报失败而重复写入。
            logger.error("Docker container cleanup failed: id=%s error=%s", cid, type(exc).__name__)

    async def close(self) -> None:
        await self.http.aclose()
