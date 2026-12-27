"""在 Worker 和 API 之间共享最近一次工具发现的公开部分。"""

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime

from langchain_mcp_adapters.sessions import Connection
from pydantic import AwareDatetime, BaseModel
from redis.exceptions import RedisError

from backend.infrastructure.observability import logger
from backend.infrastructure.storage import get_async_redis_client

_CACHE_TTL = 24 * 60 * 60
_CACHE_TIMEOUT = 0.25


class Discovery(BaseModel):
    discovered_at: AwareDatetime
    tools: dict[str, list[str]]
    failed: set[str]


def build_discovery(
    connections: dict[str, Connection], routes: dict[str, tuple[str, str]], errors: dict[str, str],
) -> Discovery:
    """只收录已注册工具的标识，不序列化工具对象、参数或异常。"""
    tools: dict[str, list[str]] = {name: [] for name in connections}
    failed = set(connections).intersection(errors)
    for full_name, (server, original) in sorted(routes.items()):
        if server not in tools:
            continue
        if not re.fullmatch(r"[\w.-]+", original):
            failed.add(server)
            continue
        tools[server].append(full_name)
    return Discovery(discovered_at=datetime.now(UTC), tools=tools, failed=failed)


def _cache_key(connections: dict[str, Connection]) -> str:
    # 同名服务切换地址或凭据后不得沿用旧工具，键中也不放明文连接参数。
    encoded = json.dumps(connections, sort_keys=True, default=str).encode()
    return "mcp:discovery:v1:" + hashlib.sha256(encoded).hexdigest()


async def publish_discovery(
    connections: dict[str, Connection], discovery: Discovery, *, if_missing: bool,
) -> None:
    try:
        async with asyncio.timeout(_CACHE_TIMEOUT):
            redis = await get_async_redis_client()
            await redis.set(
                _cache_key(connections), discovery.model_dump_json(), ex=_CACHE_TTL, nx=if_missing,
            )
    except (RedisError, OSError, ValueError, TypeError):
        logger.warning("MCP 工具目录缓存写入失败，继续使用本地工具")


async def read_discovery(connections: dict[str, Connection]) -> Discovery | None:
    if not connections:
        return None
    try:
        async with asyncio.timeout(_CACHE_TIMEOUT):
            redis = await get_async_redis_client()
            data = await redis.get(_cache_key(connections))
        if data is not None:
            snapshot = Discovery.model_validate_json(data)
            if snapshot.tools.keys() == connections.keys() and all(
                re.fullmatch(re.escape(server) + r"_[\w.-]+", name)
                for server, names in snapshot.tools.items() for name in names
            ):
                return snapshot
    except (RedisError, OSError, ValueError, TypeError):
        logger.warning("MCP 工具目录缓存不可用，仅展示部署配置")
    return None
