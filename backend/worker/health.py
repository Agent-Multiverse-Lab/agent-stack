"""检查当前主机上负责此队列的 Worker 最近是否完整执行过巡检。"""

import asyncio
import socket

from redis.asyncio import Redis

from backend.configs import config

RECONCILE_SECONDS = 30
HEALTH_TTL_SECONDS = RECONCILE_SECONDS * 3


def health_key() -> str:
    return f"{config.arq_queue_name}:recovery:{socket.gethostname()}"


async def check_health() -> bool:
    async with Redis.from_url(config.redis_url, socket_connect_timeout=3, socket_timeout=3) as client:
        return bool(await client.exists(health_key()))


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(check_health()) else 1)
